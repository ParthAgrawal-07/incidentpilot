#!/bin/sh
# Builds the public site for Vercel (vercel.json, ADR-0036) into public/: the launch page from
# web/ and the API's own run page, unchanged, at /run. Run from the repository root.
set -eu
ui=src/incidentpilot/api/ui
rm -rf public
mkdir -p public/ui
cp -R web/index.html web/site.css web/site.js web/favicon.svg web/fonts web/examples public/
cp "$ui/index.html" public/run.html
cp "$ui/app.js" public/ui/app.js
cat web/font.css "$ui/app.css" > public/ui/app.css
