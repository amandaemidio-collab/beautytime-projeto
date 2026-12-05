#!/bin/sh
sed -i "s/__PORT__/${PORT:-10000}/" /app/nginx.conf
cd /app/frontend
python -m reflex run --env prod &
nginx -c /app/nginx.conf -g "daemon off;" &
wait -n
