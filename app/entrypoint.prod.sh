#!/bin/sh

echo "============== waiting for postgres ================="

while ! nc -z $POSTGRES_HOST $POSTGRES_PORT; do
  sleep 0.1
done

echo "============== postgresql is ready =================="

# Since static.dist is mounted as shared volume, we need to move over
# the files from static.dist.backup to static.dist
echo "============== moving files from static.dist.backup to static.dist ==="
# mind the final dash after backup/ so that only the content is transfered!!!
# -O: the mount point is not owned by the app user, so setting its mtime fails (exit 23).
rsync -rltO --delete /home/app/web/eventyay/static.dist.backup/ /home/app/web/eventyay/static.dist
#echo "============== compiling translation messages ================"
#python manage.py compilemessages
#echo "============== compiling JS translation messages ================"
#python manage.py compilejsi18n
#echo "============== running collectstatic ================"
#python manage.py collectstatic --noinput
# compress now runs at image build time (Dockerfile.prod)
echo "============== running migrate ======================"
# PostgreSQL can accept connections while it is still recovering after an unclean
# shutdown, so retry a failed migrate before giving up. web has no restart policy.
max_attempts=12
case "${MIGRATE_ATTEMPTS:-}" in
  '') ;;
  *[!0-9]* | 0) echo "ignoring invalid MIGRATE_ATTEMPTS='$MIGRATE_ATTEMPTS', using $max_attempts" ;;
  *) max_attempts=$MIGRATE_ATTEMPTS ;;
esac
attempt=1
# The image build runs system checks. Background updatestyles still checks the live broker.
until python manage.py migrate --skip-checks; do
  status=$?
  if [ "$attempt" -ge "$max_attempts" ]; then
    echo "migrate failed after $attempt attempts, exiting"
    exit "$status"
  fi
  echo "migrate failed (attempt $attempt), retrying in 5 seconds"
  attempt=$((attempt + 1))
  sleep 5
done
# updatestyles only queues CSS jobs and refreshes widget JS, so it need not block startup.
echo "============== updating widget scripts (background) ="
python manage.py updatestyles &
echo "============== starting application ================="
exec "$@"
