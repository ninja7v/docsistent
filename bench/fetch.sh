#!/bin/sh
# Download the documentation used by bench.py. Upstream text changes, so results can shift.
set -e
cd "$(dirname "$0")"
raw=https://raw.githubusercontent.com
get() { mkdir -p "$(dirname "$2")"; curl -sfL "$1" -o "$2"; }
for f in quickstart api advanced/timeouts advanced/resource-limits advanced/clients advanced/transports \
         advanced/ssl environment_variables compatibility exceptions logging; do
  get $raw/encode/httpx/master/docs/$f.md real/httpx/$f.md
done
for f in persistence replication sentinel; do
  get $raw/redis/docs/main/content/operate/oss_and_stack/management/$f.md real/redis/$f.md
done
get $raw/redis/docs/main/content/develop/reference/eviction/index.md real/redis/eviction.md
get $raw/redis/redis/unstable/redis.conf real/redis/redis.conf.txt
for f in configuration tasks workers calling routing optimizing; do
  get $raw/celery/celery/main/docs/userguide/$f.rst real/celery/$f.rst
done
# More pages for the largest set.
for f in canvas monitoring periodic-tasks signals extending application debugging daemonizing security testing; do
  get $raw/celery/celery/main/docs/userguide/$f.rst real/more/$f.rst
done
for f in scaling admin config debugging; do
  get $raw/redis/docs/main/content/operate/oss_and_stack/management/$f.md real/more/redis-$f.md
done

# Thousands of pages about other subjects, for bench/recall.py --among bench/real/noise
mkdir -p real/noise
curl -fsSL https://codeload.github.com/django/django/tar.gz/refs/heads/main |
  tar xz -C real/noise --wildcards --strip-components=1 '*/docs/*.txt'
curl -fsSL https://codeload.github.com/kubernetes/website/tar.gz/refs/heads/main |
  tar xz -C real/noise --wildcards --strip-components=1 '*/content/en/docs/*.md'
