from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import random
import sys
import urllib.parse
import urllib.request
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

W, H = 860, 420
PX = 4  # pixel-art grid size

# --------------------------------------------------------------------------
# Data fetching
# --------------------------------------------------------------------------

def _get_json(url: str, token: str | None = None, timeout: int = 15):
    req = urllib.request.Request(url, headers={"User-Agent": "profile-scene"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
        req.add_header("Accept", "application/vnd.github+json")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def fetch_weather(lat: float, lon: float):
    """Return dict with local time, weather code, temp, is_day, sunrise, sunset."""
    q = urllib.parse.urlencode({
        "latitude": lat, "longitude": lon, "timezone": "auto",
        "current": "temperature_2m,weather_code,is_day",
        "daily": "sunrise,sunset", "forecast_days": 1,
    })
    d = _get_json(f"https://api.open-meteo.com/v1/forecast?{q}")
    tz = ZoneInfo(d["timezone"])
    now = dt.datetime.now(tz)
    parse = lambda s: dt.datetime.fromisoformat(s).replace(tzinfo=tz)
    return {
        "now": now,
        "tz_abbr": d.get("timezone_abbreviation", ""),
        "code": int(d["current"]["weather_code"]),
        "temp": round(float(d["current"]["temperature_2m"])),
        "sunrise": parse(d["daily"]["sunrise"][0]),
        "sunset": parse(d["daily"]["sunset"][0]),
    }


def _ago(t: dt.datetime, now: dt.datetime) -> str:
    s = max(0, int((now - t).total_seconds()))
    if s < 3600:
        return f"{max(1, s // 60)}m"
    if s < 86400:
        return f"{s // 3600}h"
    if s < 86400 * 30:
        return f"{s // 86400}d"
    return f"{s // (86400 * 30)}mo"


def fetch_pushes(user: str, token: str | None, limit: int = 5):
    """Latest public pushes: [{repo, msg, ago}] newest first."""
    now = dt.datetime.now(dt.timezone.utc)
    out = []
    events = _get_json(
        f"https://api.github.com/users/{user}/events/public?per_page=100", token)
    for ev in events:
        if ev.get("type") != "PushEvent":
            continue
        repo = ev["repo"]["name"]
        p = ev.get("payload", {})
        msg = ""
        commits = p.get("commits") or []
        if commits:
            msg = commits[-1].get("message", "")
        elif p.get("head"):
            # Newer Events API payloads may omit the commit list; look it up.
            try:
                c = _get_json(
                    f"https://api.github.com/repos/{repo}/commits/{p['head']}", token)
                msg = c["commit"]["message"]
            except Exception:
                msg = ""
        when = dt.datetime.fromisoformat(ev["created_at"].replace("Z", "+00:00"))
        branch = (p.get("ref") or "").removeprefix("refs/heads/")
        out.append({
            "repo": repo.split("/", 1)[1] if repo.lower().startswith(user.lower() + "/") else repo,
            "msg": (msg.splitlines() or [f"push to {branch or 'main'}"])[0],
            "ago": _ago(when, now),
        })
        if len(out) >= limit:
            break
    if not out:
        # No recent public push events: fall back to recently pushed repos.
        repos = _get_json(
            f"https://api.github.com/users/{user}/repos?sort=pushed&per_page={limit}", token)
        for r in repos:
            when = dt.datetime.fromisoformat(r["pushed_at"].replace("Z", "+00:00"))
            out.append({"repo": r["name"], "msg": r.get("description") or "updated",
                        "ago": _ago(when, now)})
    return out


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------

def weather_kind(code: int) -> str:
    if code in (0, 1):
        return "clear"
    if code == 2:
        return "clouds"
    if code == 3:
        return "overcast"
    if code in (45, 48):
        return "fog"
    if code in (71, 73, 75, 77, 85, 86):
        return "snow"
    if code in (95, 96, 99):
        return "storm"
    if 51 <= code <= 67 or 80 <= code <= 82:
        return "rain"
    return "clear"


WEATHER_LABEL = {
    "clear": "CLEAR", "clouds": "PARTLY CLOUDY", "overcast": "OVERCAST",
    "fog": "FOG", "rain": "RAIN", "storm": "THUNDERSTORM", "snow": "SNOW",
}


def phase_for(now, sunrise, sunset) -> str:
    edge = dt.timedelta(minutes=45)
    if sunrise - edge <= now <= sunrise + edge:
        return "dawn"
    if sunset - edge <= now <= sunset + edge:
        return "dusk"
    if sunrise + edge < now < sunset - edge:
        return "day"
    return "night"


# --------------------------------------------------------------------------
# Drawing helpers
# --------------------------------------------------------------------------

def rect(x, y, w, h, fill, extra=""):
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" {extra}/>'


def pixel_disc(cx, cy, r, fill, px=PX, extra=""):
    """A circle made of pixel rows, for the pixel-art look."""
    rows = []
    y = -r
    while y < r:
        yc = y + px / 2
        half = math.sqrt(max(0.0, r * r - yc * yc))
        half = round(half / px) * px
        if half > 0:
            rows.append(rect(cx - half, cy + y, 2 * half, px, fill))
        y += px
    return f'<g {extra}>' + "".join(rows) + "</g>"


def cloud(x, y, s, fill):
    """Blobby pixel cloud at (x, y), scale s."""
    parts = [
        pixel_disc(x + 0 * s, y + 4 * s, 10 * s, fill),
        pixel_disc(x + 14 * s, y - 2 * s, 14 * s, fill),
        pixel_disc(x + 30 * s, y + 4 * s, 10 * s, fill),
        rect(x - 6 * s, y + 4 * s, 44 * s, 10 * s, fill),
    ]
    return "".join(parts)


PALETTES = {
    #          sky top    sky bottom  wall       wall shade  floor      desk       sun/moon
    "dawn":  ("#3b4a8a", "#f4a38c", "#2a2f4a", "#22263d", "#1b1e30", "#5a3d2e", "#ffd08a"),
    "day":   ("#3f8fe0", "#a9dcff", "#2e4466", "#263955", "#1c2a40", "#6b4a35", "#ffe27a"),
    "dusk":  ("#2b2a5e", "#f08a5d", "#2b2742", "#231f37", "#1a172a", "#553a2c", "#ffb36b"),
    "night": ("#070b1a", "#16234a", "#111a2e", "#0c1424", "#0a101c", "#3a2a22", "#e9edf5"),
}


def grey_sky(top, bottom, weather):
    if weather in ("overcast", "rain", "storm", "fog", "snow"):
        mix = {"overcast": .55, "rain": .65, "storm": .75, "fog": .6, "snow": .5}[weather]
        return _mix(top, "#5b6577", mix), _mix(bottom, "#8a94a6", mix)
    return top, bottom


def _mix(a, b, t):
    a = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(a, b))


# --------------------------------------------------------------------------
# Scene
# --------------------------------------------------------------------------

def render(phase, weather, pushes, now, city, temp, tz_abbr, user):
    rnd = random.Random(42)  # fixed seed: stars & skyline stay put between runs
    sky_t, sky_b, wall, wall2, floor, desk, orb = PALETTES[phase]
    sky_t, sky_b = grey_sky(sky_t, sky_b, weather)
    dark = phase == "night"
    dim = phase in ("night", "dusk", "dawn")

    # window geometry
    wx, wy, ww, wh = 44, 44, 300, 236
    sx, sy, sw, sh = wx + 12, wy + 12, ww - 24, wh - 24  # glass

    s = []
    s.append(f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
             f'viewBox="0 0 {W} {H}" shape-rendering="crispEdges">')
    s.append("<defs>")
    s.append(f'<clipPath id="card"><rect x=".5" y=".5" width="{W-1}" height="{H-1}" rx="18"/></clipPath>')
    s.append(f'<clipPath id="glass"><rect x="{sx}" y="{sy}" width="{sw}" height="{sh}"/></clipPath>')
    s.append(f'<linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">'
             f'<stop offset="0" stop-color="{sky_t}"/><stop offset="1" stop-color="{sky_b}"/></linearGradient>')
    s.append('<radialGradient id="lamp" cx="50%" cy="0%" r="100%">'
             '<stop offset="0" stop-color="#ffd27a" stop-opacity=".55"/>'
             '<stop offset="1" stop-color="#ffd27a" stop-opacity="0"/></radialGradient>')
    s.append('<radialGradient id="screenglow" cx="50%" cy="50%" r="50%">'
             '<stop offset="0" stop-color="#3b82f6" stop-opacity=".35"/>'
             '<stop offset="1" stop-color="#3b82f6" stop-opacity="0"/></radialGradient>')
    s.append("""<style>
  text{font-family:'Segoe UI',Inter,-apple-system,Helvetica,Arial,sans-serif}
  .mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,'Liberation Mono',monospace}
  .tw{animation:tw 3s ease-in-out infinite}
  @keyframes tw{0%,100%{opacity:1}50%{opacity:.25}}
  .drift{animation:drift 60s linear infinite}
  @keyframes drift{from{transform:translateX(-40px)}to{transform:translateX(40px)}}
  .drift2{animation:drift 90s linear infinite reverse}
  .rain{animation:rain .7s linear infinite}
  @keyframes rain{from{transform:translate(0,-60px)}to{transform:translate(-18px,240px)}}
  .snow{animation:snow 7s linear infinite}
  @keyframes snow{from{transform:translate(0,-40px)}to{transform:translate(20px,250px)}}
  .flash{animation:flash 7s steps(1) infinite}
  @keyframes flash{0%,88%,92%,100%{opacity:0}89%,91%{opacity:.75}90%{opacity:.2}}
  .steam{animation:steam 3s ease-in-out infinite}
  @keyframes steam{0%{opacity:0;transform:translateY(4px)}40%{opacity:.6}100%{opacity:0;transform:translateY(-14px)}}
  .blink{animation:blink 1s steps(1) infinite}
  @keyframes blink{50%{opacity:0}}
  .tail{animation:tail 4s ease-in-out infinite;transform-origin:124px 272px}
  @keyframes tail{0%,100%{transform:rotate(0)}50%{transform:rotate(-8deg)}}
  .breathe{animation:breathe 4s ease-in-out infinite;transform-origin:96px 280px}
  @keyframes breathe{0%,100%{transform:scaleY(1)}50%{transform:scaleY(1.06)}}
  .in{animation:in .8s ease-out both}
  @keyframes in{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
</style>""")
    s.append("</defs>")
    s.append('<g clip-path="url(#card)">')

    # ---- room: wall + subtle brick rows ----
    s.append(rect(0, 0, W, H, wall))
    for row, y in enumerate(range(0, 340, 24)):
        off = 0 if row % 2 else 36
        for x in range(-off, W, 72):
            s.append(rect(x, y, 68, 20, wall2, 'opacity=".35"'))

    # ---- window: sky ----
    s.append(rect(wx, wy, ww, wh, "#0b0f19"))
    s.append(f'<g clip-path="url(#glass)">')
    s.append(f'<rect x="{sx}" y="{sy}" width="{sw}" height="{sh}" fill="url(#sky)"/>')

    # stars
    if phase == "night" and weather in ("clear", "clouds"):
        for i in range(38):
            x = sx + rnd.randrange(0, sw, PX)
            y = sy + rnd.randrange(0, sh - 80, PX)
            size = PX if rnd.random() < .75 else PX * 2 // 2 + 2
            delay = f'style="animation-delay:{rnd.random()*3:.2f}s"'
            s.append(rect(x, y, size, size, "#ffffff", f'class="tw" {delay} opacity=".9"'))
    else:
        for _ in range(38):  # keep RNG sequence stable
            rnd.randrange(0, 1); rnd.randrange(0, 1); rnd.random(); rnd.random()

    # sun / moon
    if weather not in ("overcast", "rain", "storm", "fog", "snow"):
        if phase == "night":
            mx, my = sx + 200, sy + 46
            s.append(pixel_disc(mx, my, 40, "#e9edf5", extra='opacity=".08"'))
            s.append(f'<mask id="moonmask"><rect x="{sx}" y="{sy}" width="{sw}" height="{sh}" fill="#fff"/>'
                     + pixel_disc(mx + 10, my - 6, 18, "#000") + '</mask>')
            s.append(f'<g mask="url(#moonmask)">{pixel_disc(mx, my, 22, "#e9edf5")}</g>')
        else:
            ox, oy = {"dawn": (sx + 60, sy + 150), "day": (sx + 200, sy + 50),
                      "dusk": (sx + 210, sy + 150)}[phase]
            s.append(pixel_disc(ox, oy, 44, orb, extra='opacity=".18"'))
            s.append(pixel_disc(ox, oy, 32, orb, extra='opacity=".3"'))
            s.append(pixel_disc(ox, oy, 22, orb))

    # clouds
    cloud_col = {"day": "#ffffff", "dawn": "#ffd9c7", "dusk": "#f3b19b", "night": "#4b5674"}[phase]
    if weather in ("overcast", "rain", "storm", "snow", "fog"):
        cloud_col = _mix(cloud_col, "#7c8799", .6)
    n_clouds = {"clear": 1, "clouds": 3, "overcast": 6, "fog": 4, "rain": 6, "storm": 7, "snow": 5}[weather]
    spots = [(sx + 30, sy + 40, 1), (sx + 150, sy + 70, 1), (sx + 200, sy + 20, 1),
             (sx + 60, sy + 100, 1), (sx - 10, sy + 10, 1), (sx + 110, sy + 14, 1),
             (sx + 230, sy + 110, 1)]
    if weather == "clear" and phase == "night":
        n_clouds = 0
    for i, (cx, cy, sc) in enumerate(spots[:n_clouds]):
        cls = "drift" if i % 2 == 0 else "drift2"
        op = ".95" if weather in ("overcast", "rain", "storm") else ".85"
        s.append(f'<g class="{cls}" opacity="{op}">{cloud(cx, cy, sc * 1, cloud_col)}</g>')

    # skyline
    base = sy + sh
    x = sx - 4
    bcol = _mix(sky_b, "#0b0f19", .78 if not dark else .55)
    while x < sx + sw:
        bw = rnd.choice([24, 28, 32, 36, 40])
        bh = rnd.choice([40, 52, 64, 76, 92, 104])
        s.append(rect(x, base - bh, bw, bh, bcol))
        for wy_ in range(base - bh + 8, base - 6, 12):
            for wx_ in range(x + 4, x + bw - 6, 8):
                lit = rnd.random()
                if dark or phase == "dusk":
                    if lit < (.45 if dark else .25):
                        s.append(rect(wx_, wy_, 4, 4, "#ffd36b", 'opacity=".9"'))
                elif lit < .3:
                    s.append(rect(wx_, wy_, 4, 4, _mix(bcol, "#ffffff", .18)))
        x += bw + 4

    # fog bands
    if weather == "fog":
        for i, fy in enumerate((sy + 90, sy + 130, sy + 170)):
            s.append(rect(sx, fy, sw, 22, "#c9d1dc", f'opacity="{.35 + .1*i:.2f}" class="drift"'))

    # rain / storm / snow
    if weather in ("rain", "storm"):
        s.append('<g stroke="#b7cbe6" stroke-width="2" opacity=".7" shape-rendering="auto">')
        for i in range(46):
            x0 = sx + rnd.randrange(0, sw + 20)
            y0 = sy + rnd.randrange(0, sh)
            s.append(f'<line x1="{x0}" y1="{y0}" x2="{x0-3}" y2="{y0+12}" class="rain" '
                     f'style="animation-delay:-{rnd.random()*.7:.2f}s"/>')
        s.append("</g>")
    if weather == "storm":
        s.append(rect(sx, sy, sw, sh, "#ffffff", 'class="flash" opacity="0"'))
        s.append('<polyline points="{},{} {},{} {},{} {},{}" fill="none" stroke="#fff6b0" '
                 'stroke-width="3" class="flash" opacity="0"/>'.format(sx + 190, sy, sx + 176, sy + 40,
                                                            sx + 192, sy + 44, sx + 170, sy + 92))
    if weather == "snow":
        for i in range(40):
            x0 = sx + rnd.randrange(0, sw, PX)
            y0 = sy + rnd.randrange(0, sh, PX)
            s.append(rect(x0, y0, 4, 4, "#ffffff",
                          f'class="snow" style="animation-delay:-{rnd.random()*7:.2f}s" opacity=".9"'))
    s.append("</g>")  # end glass clip

    # glass tint + frame + mullions
    s.append(rect(sx, sy, sw, sh, "#ffffff", 'opacity=".04"'))
    s.append(rect(sx + 12, sy + 12, 8, 60, "#ffffff", 'opacity=".10"'))
    s.append(rect(sx + 24, sy + 12, 4, 32, "#ffffff", 'opacity=".08"'))
    frame = "#2a2f3a" if dark else "#3a4352"
    s.append(f'<rect x="{wx}" y="{wy}" width="{ww}" height="{wh}" fill="none" stroke="{frame}" stroke-width="12"/>')
    s.append(rect(sx + sw // 2 - 4, sy, 8, sh, frame))
    s.append(rect(sx, sy + sh // 2 - 4, sw, 8, frame))
    # sill
    s.append(rect(wx - 16, wy + wh, ww + 32, 12, "#4a5262" if not dark else "#2d3340"))
    s.append(rect(wx - 16, wy + wh + 12, ww + 32, 4, "#00000055"))

    # daylight shaft on floor
    if phase in ("day", "dawn", "dusk") and weather in ("clear", "clouds"):
        tint = {"day": "#fff6d8", "dawn": "#ffc9a0", "dusk": "#ffb380"}[phase]
        s.append(f'<polygon points="{wx+20},{wy+wh+16} {wx+ww-20},{wy+wh+16} '
                 f'{wx+ww+120},{H} {wx+80},{H}" fill="{tint}" opacity=".07"/>')

    # ---- cat on the sill (original pixel sprite) ----
    cat = "#e0904a" if not dark else "#8a5a35"
    cat2 = _mix(cat, "#000000", .25)
    cy0 = wy + wh - 24
    s.append('<g class="breathe">')
    for (x_, y_, w_, h_) in [(76, 12, 48, 12), (72, 16, 56, 8), (80, 8, 36, 4)]:
        s.append(rect(x_, cy0 + y_, w_, h_, cat))
    for x_ in (88, 100, 112):
        s.append(rect(x_, cy0 + 12, 4, 8, cat2))
    s.append("</g>")
    # head
    s.append(rect(56, cy0 + 4, 28, 20, cat))
    s.append(rect(56, cy0 - 4, 8, 8, cat)); s.append(rect(76, cy0 - 4, 8, 8, cat))
    s.append(rect(58, cy0 - 2, 4, 4, "#f2a3a3")); s.append(rect(78, cy0 - 2, 4, 4, "#f2a3a3"))
    eye = "#2b1a10"
    s.append(rect(62, cy0 + 12, 6, 2, eye)); s.append(rect(72, cy0 + 12, 6, 2, eye))
    s.append(rect(68, cy0 + 16, 4, 3, "#f2a3a3"))
    # tail
    s.append(f'<g class="tail">{rect(124, cy0 + 16, 20, 6, cat)}{rect(140, cy0 + 10, 6, 10, cat)}</g>')
    if dark:
        s.append('<text x="92" y="{}" font-size="11" font-weight="700" fill="#8ba3c7" opacity=".8" '
                 'class="tw">z</text>'.format(cy0 - 4))
        s.append('<text x="102" y="{}" font-size="9" font-weight="700" fill="#8ba3c7" opacity=".6" '
                 'class="tw" style="animation-delay:.7s">z</text>'.format(cy0 - 14))

    # ---- plant on the sill ----
    px0 = wx + ww - 52
    s.append(rect(px0, wy + wh - 20, 28, 20, "#b5653d"))
    s.append(rect(px0 - 2, wy + wh - 24, 32, 6, "#c97a4f"))
    leaf = "#3fb950" if not dark else "#2a7a3a"
    for (lx, ly, lw, lh) in [(px0 + 12, -52, 4, 30), (px0 + 4, -44, 8, 4), (px0 + 0, -48, 4, 8),
                             (px0 + 16, -40, 8, 4), (px0 + 24, -46, 4, 8), (px0 + 8, -34, 4, 12),
                             (px0 + 18, -30, 4, 8), (px0 + 14, -58, 4, 8)]:
        s.append(rect(lx, wy + wh + ly, lw, lh, leaf))

    # ---- wall clock with the real time ----
    ccx, ccy, cr = 388, 70, 24
    s.append(f'<circle cx="{ccx}" cy="{ccy}" r="{cr+4}" fill="#1f2633" shape-rendering="auto"/>')
    s.append(f'<circle cx="{ccx}" cy="{ccy}" r="{cr}" fill="{"#d9dee7" if not dark else "#9aa3b3"}" shape-rendering="auto"/>')
    for k in range(12):
        a = k * math.pi / 6
        s.append(rect(round(ccx + (cr - 5) * math.sin(a)) - 1, round(ccy - (cr - 5) * math.cos(a)) - 1, 2, 2, "#1f2633"))
    h_ang = ((now.hour % 12) + now.minute / 60) * math.pi / 6
    m_ang = now.minute * math.pi / 30
    s.append(f'<line x1="{ccx}" y1="{ccy}" x2="{ccx + 12*math.sin(h_ang):.1f}" y2="{ccy - 12*math.cos(h_ang):.1f}" '
             f'stroke="#1f2633" stroke-width="3" stroke-linecap="round" shape-rendering="auto"/>')
    s.append(f'<line x1="{ccx}" y1="{ccy}" x2="{ccx + 18*math.sin(m_ang):.1f}" y2="{ccy - 18*math.cos(m_ang):.1f}" '
             f'stroke="#1f6feb" stroke-width="2" stroke-linecap="round" shape-rendering="auto"/>')

    # ---- floor & desk ----
    s.append(rect(0, 340, W, H - 340, floor))
    s.append(rect(0, 340, W, 4, _mix(floor, "#ffffff", .06)))
    dx0, dx1, dtop = 364, 836, 300
    if dim:
        s.append(f'<ellipse cx="612" cy="196" rx="260" ry="150" fill="url(#screenglow)" shape-rendering="auto"/>')
    s.append(rect(dx0, dtop, dx1 - dx0, 12, desk))
    s.append(rect(dx0, dtop + 12, dx1 - dx0, 4, _mix(desk, "#000000", .35)))
    for lx in (dx0 + 12, dx1 - 24):
        s.append(rect(lx, dtop + 16, 12, 340 - dtop - 16 + 20, _mix(desk, "#000000", .2)))
    # drawer unit
    s.append(rect(dx1 - 120, dtop + 16, 84, 64, _mix(desk, "#000000", .1)))
    s.append(rect(dx1 - 92, dtop + 34, 28, 4, _mix(desk, "#ffffff", .25)))
    s.append(rect(dx1 - 92, dtop + 60, 28, 4, _mix(desk, "#ffffff", .25)))

    # ---- lamp ----
    if dark or phase == "dusk":
        s.append(f'<polygon points="374,150 410,150 470,300 312,300" fill="url(#lamp)" shape-rendering="auto"/>')
    s.append(rect(368, 292, 40, 8, "#2b3240"))
    s.append(rect(386, 156, 6, 136, "#3a4352"))
    s.append(rect(372, 136, 40, 8, "#3a4352"))
    s.append(rect(364, 144, 56, 12, "#58a6ff" if not dark else "#3b6fb6"))
    s.append(rect(376, 156, 32, 4, "#fff1c1" if (dark or phase == "dusk") else "#5b6577"))

    # ---- mug with steam ----
    mx0 = 440
    s.append(rect(mx0, 280, 20, 20, "#e6edf3"))
    s.append(rect(mx0 + 20, 284, 6, 4, "#e6edf3")); s.append(rect(mx0 + 24, 284, 4, 12, "#e6edf3"))
    s.append(rect(mx0 + 20, 292, 6, 4, "#e6edf3"))
    s.append(rect(mx0 + 4, 284, 12, 4, "#1f6feb"))
    for i, ox in enumerate((4, 10)):
        s.append(rect(mx0 + ox, 264, 3, 12, "#e6edf3",
                      f'class="steam" style="animation-delay:{i*1.4:.1f}s" opacity="0"'))

    # ---- monitor ----
    mX, mY, mW, mH = 474, 96, 344, 184
    s.append(rect(mX + mW // 2 - 14, mY + mH, 28, 16, "#2b3240"))
    s.append(rect(mX + mW // 2 - 44, mY + mH + 14, 88, 6, "#3a4352"))
    s.append(rect(mX - 4, mY - 4, mW + 8, mH + 8, "#0b0f19"))
    s.append(rect(mX, mY, mW, mH, "#1f2633"))
    scX, scY, scW, scH = mX + 10, mY + 10, mW - 20, mH - 24
    s.append(rect(scX, scY, scW, scH, "#0d1117"))
    s.append(rect(mX + mW - 20, mY + mH - 10, 6, 4, "#3fb950"))  # power LED
    # title bar
    s.append(rect(scX, scY, scW, 16, "#161b22"))
    for i, c in enumerate(("#ff5f56", "#ffbd2e", "#27c93f")):
        s.append(f'<circle cx="{scX + 10 + i*12}" cy="{scY + 8}" r="3.5" fill="{c}" shape-rendering="auto"/>')
    s.append(f'<text x="{scX + scW/2}" y="{scY + 12}" class="mono" font-size="9" fill="#8b949e" '
             f'text-anchor="middle">{escape(user)} — latest pushes</text>')
    # terminal lines
    ty = scY + 32
    s.append(f'<text x="{scX + 8}" y="{ty}" class="mono" font-size="10.5" fill="#3fb950">$ '
             f'<tspan fill="#e6edf3">git log --pushes -n {len(pushes) or 5}</tspan></text>')
    colors = ["#58a6ff", "#3fb950", "#a371f7", "#f2c811", "#39c5cf"]
    max_repo, max_msg = 14, 27
    for i, p in enumerate(pushes[:5]):
        y = ty + 20 + i * 18
        repo = p["repo"] if len(p["repo"]) <= max_repo else p["repo"][:max_repo - 1] + "…"
        msg = p["msg"] if len(p["msg"]) <= max_msg else p["msg"][:max_msg - 1] + "…"
        s.append(f'<g class="in" style="animation-delay:{.15 + i*.15:.2f}s">'
                 f'<rect x="{scX + 8}" y="{y - 7}" width="4" height="4" fill="{colors[i % 5]}"/>'
                 f'<text x="{scX + 18}" y="{y}" class="mono" font-size="10.5" font-weight="700" '
                 f'fill="{colors[i % 5]}">{escape(repo)}</text>'
                 f'<text x="{scX + 118}" y="{y}" class="mono" font-size="10.5" fill="#c9d1d9">{escape(msg)}</text>'
                 f'<text x="{scX + scW - 8}" y="{y}" class="mono" font-size="10.5" fill="#8b949e" '
                 f'text-anchor="end">{escape(p["ago"])}</text></g>')
    if not pushes:
        s.append(f'<text x="{scX + 8}" y="{ty + 20}" class="mono" font-size="10.5" fill="#8b949e">'
                 f'no public pushes yet</text>')
    cy_ = ty + 20 + min(len(pushes), 5) * 18
    s.append(f'<text x="{scX + 8}" y="{cy_}" class="mono" font-size="10.5" fill="#3fb950">$ '
             f'<tspan class="blink" fill="#e6edf3">█</tspan></text>')
    # screen reflection
    s.append(rect(scX, scY, scW, scH, "#ffffff", 'opacity=".02"'))

    # keyboard
    s.append(rect(560, 292, 150, 8, "#2b3240"))
    for k in range(564, 706, 8):
        s.append(rect(k, 293, 6, 3, "#4a5262"))

    # room darkness overlay at night (keeps screen & lamp bright by drawing before? simple tint)
    if dark:
        s.append(rect(0, 330, W, H - 330, "#000000", 'opacity=".25"'))

    # ---- status bar ----
    s.append(rect(0, H - 40, W, 40, "#0d1117", 'opacity=".82"'))
    s.append(rect(0, H - 40, W, 1, "#388bfd", 'opacity=".35"'))
    phase_lbl = {"dawn": "DAWN", "day": "DAY", "dusk": "DUSK", "night": "NIGHT"}[phase]
    temp_txt = f"{temp}°C · " if temp is not None else ""
    left = f"{city.upper()} · {temp_txt}{WEATHER_LABEL[weather]} · {phase_lbl}"
    s.append(f'<circle cx="30" cy="{H-20}" r="4" fill="#3fb950" class="tw" shape-rendering="auto"/>')
    s.append(f'<text x="44" y="{H-16}" font-size="12" font-weight="700" fill="#8b949e" '
             f'letter-spacing="2">{escape(left)}</text>')
    stamp = now.strftime("%a %d %b · %H:%M") + (f" {tz_abbr}" if tz_abbr else "")
    s.append(f'<text x="{W-28}" y="{H-16}" font-size="12" font-weight="700" fill="#58a6ff" '
             f'text-anchor="end" letter-spacing="1">UPDATED {escape(stamp.upper())}</text>')

    s.append("</g>")
    s.append(f'<rect x=".5" y=".5" width="{W-1}" height="{H-1}" rx="18" fill="none" '
             f'stroke="#1f6feb" stroke-opacity=".6"/>')
    s.append("</svg>")
    return "\n".join(s)


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

DEMO_PUSHES = [
    {"repo": "AskMyDocs", "msg": "feat: cite page numbers in answers", "ago": "2h"},
    {"repo": "pdf", "msg": "fix: mobile layout for merge tool", "ago": "9h"},
    {"repo": "AkhilMittakola153", "msg": "update profile scene", "ago": "1d"},
    {"repo": "customerchurn", "msg": "tune random forest depth", "ago": "3d"},
    {"repo": "AI-Text-Assistant", "msg": "add streaming fallback model", "ago": "5d"},
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", choices=list(PALETTES), help="offline preview phase")
    ap.add_argument("--weather", choices=list(WEATHER_LABEL), default="clear")
    ap.add_argument("--out", default=os.environ.get("OUT", "dist/scene.svg"))
    a = ap.parse_args()

    user = os.environ.get("GH_USER") or "AkhilMittakola153"
    city = os.environ.get("CITY") or "Hyderabad"
    lat = float(os.environ.get("LAT") or 17.385)
    lon = float(os.environ.get("LON") or 78.4867)
    tzname = os.environ.get("TZ_NAME") or "Asia/Kolkata"
    token = os.environ.get("GITHUB_TOKEN")

    if a.demo:
        tz = ZoneInfo(tzname)
        hour = {"dawn": 6, "day": 11, "dusk": 18, "night": 23}[a.demo]
        now = dt.datetime.now(tz).replace(hour=hour, minute=32)
        svg = render(a.demo, a.weather, DEMO_PUSHES, now, city, 27, "IST", user)
    else:
        try:
            w = fetch_weather(lat, lon)
            now, phase = w["now"], phase_for(w["now"], w["sunrise"], w["sunset"])
            weather, temp, abbr = weather_kind(w["code"]), w["temp"], w["tz_abbr"]
        except Exception as e:  # weather is decoration: never fail the run
            print(f"weather lookup failed: {e}", file=sys.stderr)
            now = dt.datetime.now(ZoneInfo(tzname))
            h = now.hour
            phase = "dawn" if h == 6 else "day" if 7 <= h < 18 else "dusk" if h == 18 else "night"
            weather, temp, abbr = "clear", None, now.strftime("%Z")
        try:
            pushes = fetch_pushes(user, token)
        except Exception as e:
            print(f"push lookup failed: {e}", file=sys.stderr)
            pushes = []
        svg = render(phase, weather, pushes, now, city, temp, abbr, user)
        print(f"{phase} / {weather} / {len(pushes)} pushes")

    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(svg)
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
