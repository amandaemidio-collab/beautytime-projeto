#!/bin/sh
sed -i "s/__PORT__/${PORT:-10000}/" /app/nginx.conf
cd /app/frontend
python -m reflex run --env prod --backend-only &
python -m reflex run --env prod --frontend-only &
nginx -c /app/nginx.conf -g "daemon off;" &
wait
