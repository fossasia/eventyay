# Setting up Eventyay from Scratch

## Assumptions

We assume in the following that a server `server` is available, root
access is available.

We assume that the server is based on Ubuntu, what we are generally using.
If you use a different distribution, several commands needs to be adjusted.

## Variables

We assume that the following variables are set:

```
USER
```

The user which will run the deployment

```
DEPLOYMENT_NAME
```

some string that can work as directory name, without any whitespace,
and preferably within the ASCII character set.

```
DATA_DIR
```

The location where all data (postgres, uploaded data, static files, ..)
are placed. This location MUST be readable by nginx.

```
MANAGEMENT_EMAIL
```

The email address that is responsible for the "DevOps" part of the
deployment (used for certbot/ssl, emails in case of errors, etc)


## Create the server

See above - we assume this is done

Necessary size: 4G mem, maybe 80G disk

## Log into server and update

```root@server
apt update
apt upgrade
```

## Docker install

```root@server
apt remove $(dpkg --get-selections docker.io docker-compose docker-compose-v2 docker-doc podman-docker containerd runc | cut -f1)

# Add Docker's official GPG key:
apt update
apt install ca-certificates curl
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc

# Add the repository to Apt sources:
tee /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")
Components: stable
Signed-By: /etc/apt/keyrings/docker.asc
EOF

apt update


apt install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

## Restart system

```root@server
systemctl reboot
```

## Create user $USER

Note that we have to change the readability of the $USER user homedir,
since files below it will need to be readable for the web server.

```root@server
adduser $USER
# add to docker group
adduser $USER docker
# the following is necessary that the nginx server has access to
# the data files it should server
chmod 0755 /home/$USER
```

## Create deployment data directories in `$DATA_DIR`

Reminder: We need `$USER` and `$DEPLOYMENT_NAME` begin defined!

If `$DATA_DIR` is relative (not starting with `/`), it will
be relative to `/home/$USER/$DEPLOYMENT_NAME`:

```root@server
if [[ $DATA_DIR == /* ]] ; then
  FULL_DATA_DIR=$DATA_DIR
else
  FULL_DATA_DIR=/home/$USER/$DEPLOYMENT_NAME/$DATA_DIR
fi

mkdir -p $FULL_DATA_DIR
mkdir $FULL_DATA_DIR/data
mkdir $FULL_DATA_DIR/postgres
mkdir $FULL_DATA_DIR/static
chown -R $USER:$USER $FULL_DATA_DIR
chown -R $USER:$USER /home/$USER/$DEPLOYMENT_NAME
chown 100:101 $FULL_DATA_DIR/data
chmod ugo+rwx $FULL_DATA_DIR/static
```

## Install nginx

```root@server
apt install nginx ssl-cert certbot python3-certbot-nginx
```

## Set up deployment data

Note, this should run as user $USER

You probably need to again set DEPLOYMENT_NAME and USER !!!

```$USER@server
cd /home/$USER/$DEPLOYMENT_NAME
git clone https://github.com/fossasia/eventyay.git
cd eventyay
git checkout main
cd ..
ln -s eventyay/deployment/docker-compose.yml .
if [ ! -r .env ] ; then
  cp eventyay/deployment/env.sample .env
fi
```

***IMPORTANT: EDIT .env***

Change at least `SERVER_NAME` and the `CHANGEME` entries.

## Install the nginx entry

```root@server
cp /home/$USER/$DEPLOYMENT_NAME/eventyay/deployment/nginx/enext-direct /etc/nginx/sites-available
```

***IMPORTANT: EDIT /etc/nginx/sites-available/enext-direct***

- change `SERVER_NAME`
- change `<PATH_TO>` to the **full** path to `$DATA_DIR`


### ssl update

Make sure to run this only AFTER you have pointed the DNS for the domain
to the correct IP !

```
certbot -m $MANAGEMENT_EMAIL --agree-tos --nginx
```

## Install fdupes and rclone

```root@server
apt install fdupes rclone
```

## Install and edit backup files

Install the files from `server-setup/scripts/` to `/usr/local/bin`
and ensure they are 0755 permissions.


## Set up rclone for $USER

```$USER@server
mkdir -p ~/.config/rclone
```
create `.config/rclone/rclone.conf` with 0600 perm and the following content,
replacing `<ACCOUNT_ID>` and `<ACCOUNT_KEY>` with correct values.

Note that one can use a different `type` here, the outer `b2` is just a tag.
```
[backup_service]
type = b2
account = <ACCOUNT_ID>
key = <ACCOUNT_KEY>
```

## Create /var/log/fossasia

```root@server
mkdir -p /var/log/fossasia
chown $USER:$USER /var/log/fossasia
```

## Create crontab for $USER

**Edit** the `server-setup/crontab` according to the explanations there
(replace ENVFILE path and UUIDs for healthcheck) and install it as
crontab of user `$USER`.


## Move of database

Only if that is necessary

On old server
- `docker compose down`
- `docker compose up -d db`
- `docker exec eventyay-next-db pg_dump -F tar  -U eventyay-prod-user eventyay_prod > eventyay_prod-$(date +%Y%m%d).tar`
- `cd /home/fossasia/DEPLOYMENT/data ; tar -cvzf ../data.tar.gz data`

Move the .tar and data.tar.gz to the new server

On new server
- `docker compose up -d db`
- `docker exec -i eventyay-next-db pg_restore --clean --verbose -U eventyay-prod-user -d eventyay_prod <eventyay_prod-$(date +%Y%m%d).tar`
- `cd /home/fossasia/DEPLOYMENT/data ; tar -cvzf ~/data.tar.gz`


## Start up

`docker compose up -d`

### Enable migration-aware startup on an existing installation

When the image containing `wait_for_migrations` is available for your deployment tag, apply the matching Compose file. Watchtower reuses the existing container commands, so pulling the updated image alone does not activate the checks for the worker, beat, or websocket containers.

Run the following commands from the deployment directory.

```sh
docker compose stop watchtower &&
  docker compose pull web websocket worker worker-heavy beat &&
  docker compose up -d web websocket worker worker-heavy beat
```

Check `docker compose logs web` for a successful migration and verify that web and the other app services have started before running `docker compose up -d watchtower`. If migration fails, web exits and new workers wait while migrations remain pending. For schema changes that break compatibility with the running release, stop the affected services before applying the migration.
