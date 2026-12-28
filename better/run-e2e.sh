#!/bin/sh
# Runs better/e2e.py against IMAGE on a throwaway instance (with Redis, like a
# typical deployment), then removes everything it started. Used by CI and locally.
#
#   better/run-e2e.sh cloudreve-better:4.20.0 [expected-version]
#
# Fails if a check fails, if the server logs an error or panic, or if the server
# does not report expected-version.
set -eu

IMAGE=$1
EXPECTED_VERSION=${2:-}
PORT=${E2E_PORT:-5299}
NAME=cloudreve-better-e2e-$$
HERE=$(cd "$(dirname "$0")" && pwd)
MEDIA=$(mktemp -d)

cleanup() {
  docker rm -fv "$NAME" "$NAME-redis" >/dev/null 2>&1 || true
  docker network rm "$NAME" >/dev/null 2>&1 || true
  rm -rf "$MEDIA"
}
trap cleanup EXIT

docker network create "$NAME" >/dev/null
docker run -d --name "$NAME-redis" --network "$NAME" redis:7-alpine >/dev/null
docker run -d --name "$NAME" --network "$NAME" -e CR_CONF_Redis.Server="$NAME-redis:6379" \
  -p "127.0.0.1:$PORT:5212" "$IMAGE" >/dev/null

i=0
until curl -sf -o /dev/null "http://127.0.0.1:$PORT/api/v4/site/ping"; do
  i=$((i + 1))
  if [ "$i" -ge 60 ]; then
    echo "Server did not start:"; docker logs "$NAME" 2>&1 | tail -30; exit 1
  fi
  sleep 2
done

banner=$(docker logs "$NAME" 2>&1 | grep -E 'V[0-9]+\.[0-9]+\.[0-9]+ +Commit' || true)
echo "Server: $banner"
if [ -n "$EXPECTED_VERSION" ] && ! echo "$banner" | grep -q "V$EXPECTED_VERSION "; then
  echo "FAIL server does not report version $EXPECTED_VERSION"; exit 1
fi

# Small video and picture for the thumbnail and media info checks, made with the
# image's own ffmpeg.
docker exec "$NAME" sh -c 'ffmpeg -loglevel error -y -f lavfi -i testsrc=duration=3:size=320x240:rate=10 -pix_fmt yuv420p /tmp/clip.mp4 && ffmpeg -loglevel error -y -f lavfi -i testsrc=size=640x480 -frames:v 1 /tmp/pic.jpg'
docker cp -q "$NAME:/tmp/clip.mp4" "$MEDIA/clip.mp4"
docker cp -q "$NAME:/tmp/pic.jpg" "$MEDIA/pic.jpg"

status=0
python3 -I "$HERE/e2e.py" "http://127.0.0.1:$PORT" --media "$MEDIA" || status=1

# Files uploaded with {owner_path} sit in the owner's folder, whoever sent them.
for f in "1/Rewind/Deadlock/Deep/*v-owner.txt" "1/Rewind/Deadlock/Deep/*v-friend.txt" "1/Rewind/New/Sub/*v-new.txt"; do
  if docker exec "$NAME" sh -c "ls /cloudreve/owner-vars/$f" >/dev/null 2>&1; then
    echo "PASS on disk: owner-vars/$f"
  else
    echo "FAIL not on disk: owner-vars/$f"; status=1
  fi
done

errors=$(docker logs "$NAME" 2>&1 | grep -E '\[Error\]|panic' || true)
if [ -n "$errors" ]; then
  echo "FAIL the server logged errors:"; echo "$errors" | head -20
  status=1
else
  echo "PASS no errors in the server logs"
fi
exit $status
