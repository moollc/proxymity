"""Proxymity app icon v2. Generates proxymity-icon-v2.svg (1024 canvas, macOS icon grid: 824 squircle, 100 px margin)."""
import math
C = 512
def squircle(a=412, n=4.5, steps=720):
    pts = []
    for i in range(steps):
        t = 2 * math.pi * i / steps
        c, s = math.cos(t), math.sin(t)
        x = a * math.copysign(abs(c) ** (2 / n), c); y = a * math.copysign(abs(s) ** (2 / n), s)
        pts.append((C + x, C + y))
    return 'M ' + ' L '.join(f'{x:.1f},{y:.1f}' for x, y in pts) + ' Z'
def pol(r, deg):
    a = math.radians(deg - 90)
    return C + r * math.cos(a), C + r * math.sin(a)
# 24 ticks (24 fps); the 4 quarter ticks are longer
ticks = []
for k in range(24):
    major = k % 6 == 0
    r1, r2 = (322, 350) if major else (330, 346)
    x1, y1 = pol(r1, k * 15); x2, y2 = pol(r2, k * 15)
    op = 0.55 if major else 0.26
    w = 7 if major else 5
    ticks.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="#fff" stroke-opacity="{op}" stroke-width="{w}" stroke-linecap="round"/>')
R = 276                      # progress ring radius
SWEEP = 252                  # degrees of coral progress, clockwise from 12 o'clock
def arc(r, a0, a1):
    x0, y0 = pol(r, a0); x1, y1 = pol(r, a1); large = 1 if (a1 - a0) % 360 > 180 else 0
    return f'M {x0:.1f},{y0:.1f} A {r},{r} 0 {large} 1 {x1:.1f},{y1:.1f}'
ex, ey = pol(R, SWEEP)
svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="1024" height="1024">
  <defs>
    <linearGradient id="tile" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#2b2c35"/><stop offset=".45" stop-color="#17171c"/><stop offset="1" stop-color="#0c0c10"/></linearGradient>
    <radialGradient id="sheen" cx=".5" cy="0" r=".9"><stop offset="0" stop-color="#fff" stop-opacity=".16"/><stop offset=".5" stop-color="#fff" stop-opacity=".02"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></radialGradient>
    <radialGradient id="ambient" cx=".5" cy=".5" r=".5"><stop offset="0" stop-color="#e8583d" stop-opacity=".11"/><stop offset="1" stop-color="#e8583d" stop-opacity="0"/></radialGradient>
    <linearGradient id="bezel" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#8b8f9f" stop-opacity=".75"/><stop offset=".5" stop-color="#3a3b46" stop-opacity=".25"/><stop offset="1" stop-color="#050507" stop-opacity=".9"/></linearGradient>
    <linearGradient id="coral" gradientUnits="userSpaceOnUse" x1="{C-R}" y1="{C-R}" x2="{C+R}" y2="{C+R}"><stop offset="0" stop-color="#ff8a6b"/><stop offset=".55" stop-color="#ee5a3d"/><stop offset="1" stop-color="#c8391f"/></linearGradient>
    <linearGradient id="pfill" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ffffff"/><stop offset="1" stop-color="#d9dbe6"/></linearGradient>
    <filter id="drop" x="-20%" y="-20%" width="140%" height="150%" filterUnits="objectBoundingBox"><feDropShadow dx="0" dy="22" stdDeviation="24" flood-color="#000" flood-opacity=".55"/></filter>
    <filter id="glow" x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="14"/></filter>
    <filter id="pshadow" x="-30%" y="-30%" width="160%" height="170%"><feDropShadow dx="0" dy="10" stdDeviation="10" flood-color="#000" flood-opacity=".55"/></filter>
    <filter id="noise" x="0" y="0" width="100%" height="100%"><feTurbulence type="fractalNoise" baseFrequency=".9" numOctaves="2" seed="7" result="n"/><feColorMatrix type="matrix" values="0 0 0 0 1  0 0 0 0 1  0 0 0 0 1  0 0 0 .05 0"/></filter>
    <clipPath id="tileclip"><path d="{squircle()}"/></clipPath>
  </defs>
  <g filter="url(#drop)"><path d="{squircle()}" fill="url(#tile)"/></g>
  <g clip-path="url(#tileclip)">
    <rect width="1024" height="1024" fill="url(#sheen)"/>
    <rect width="1024" height="1024" filter="url(#noise)" opacity=".7"/>
    <circle cx="{C}" cy="{C}" r="400" fill="url(#ambient)"/>
    <!-- dial: 24 ticks = 24 fps -->
    {''.join(ticks)}
    <!-- ring track and coral progress (the master being worked through) -->
    <path d="{arc(R, 0, 359.9)}" fill="none" stroke="#fff" stroke-opacity=".07" stroke-width="26"/>
    <path d="{arc(R, 0, SWEEP)}" fill="none" stroke="#e8583d" stroke-opacity=".75" stroke-width="30" filter="url(#glow)"/>
    <path d="{arc(R, 0, SWEEP)}" fill="none" stroke="url(#coral)" stroke-width="26" stroke-linecap="round"/>
    <path d="{arc(R, 2, SWEEP-2)}" fill="none" stroke="#fff" stroke-opacity=".28" stroke-width="5" stroke-linecap="round" transform="translate(0,-5)"/>
    <!-- the proxy node: close to the master, linked to it -->
    <circle cx="{ex:.1f}" cy="{ey:.1f}" r="46" fill="#ff7356" fill-opacity=".35" filter="url(#glow)"/>
    <circle cx="{ex:.1f}" cy="{ey:.1f}" r="27" fill="url(#coral)"/>
    <circle cx="{ex:.1f}" cy="{ey:.1f}" r="12" fill="#fff"/>
    <!-- geometric P -->
    <path d="M 441,664 V 372 H 524 A 80,80 0 0 1 524,532 H 441" fill="none" stroke="url(#pfill)" stroke-width="66" stroke-linecap="round" stroke-linejoin="round" filter="url(#pshadow)"/>
  </g>
  <path d="{squircle(a=411.2)}" fill="none" stroke="url(#bezel)" stroke-width="2.6"/>
</svg>'''
open('proxymity-icon-v2.svg', 'w').write(svg)
print('written', len(svg))
