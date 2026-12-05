#!/bin/sh
# Fail the container start if compress/migrate/updatestyles error. Without this,
# a failed migrate can leave new code running against an old schema (e.g. #7879
# access-code M2M tables missing → HTTP 500 on create/list).
set -eu

echo "============== waiting for postgres ================="

while ! nc -z "$POSTGRES_HOST" "$POSTGRES_PORT"; do
  sleep 0.1
done

echo "============== postgresql is ready =================="

# Since static.dist is mounted as shared volume, we need to move over
# the files from static.dist.backup to static.dist
echo "============== moving files from static.dist.backup to static.dist ==="
# mind the final dash after backup/ so that only the content is transfered!!!
rsync -rltvz --delete /home/app/web/eventyay/static.dist.backup/ /home/app/web/eventyay/static.dist
#echo "============== compiling translation messages ================"
#python manage.py compilemessages
#echo "============== compiling JS translation messages ================"
#python manage.py compilejsi18n
#echo "============== running collectstatic ================"
#python manage.py collectstatic --noinput
echo "============== running compress ====================="
python manage.py compress
echo "============== running migrate ======================"
python manage.py migrate --noinput
echo "============== updating widget scripts ============="
python manage.py updatestyles
echo "============== starting application ================="
exec "$@"
