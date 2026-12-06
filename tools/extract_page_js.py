#!/usr/bin/env python3
"""Write the page's main <script> to a file so a JavaScript tool can read it. Usage: extract_page_js.py <page.html> <out.js>"""
import re
import sys

html = open(sys.argv[1], encoding='utf-8').read()
scripts = re.findall(r'<script[^>]*>(.*?)</script>', html, re.S)
open(sys.argv[2], 'w', encoding='utf-8').write(max(scripts, key=len))
