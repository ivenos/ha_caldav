#!/usr/bin/env bash
set -euo pipefail

server="${1:?usage: live-test.sh <server> [tag] [-- pytest args]}"
shift || true
tag="latest"
if [[ -n "${1:-}" && "${1:-}" != -* ]]; then
  tag="$1"
  shift
fi
[[ "${1:-}" == "--" ]] && shift

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/.." && pwd)"
name="ha-caldav-live-$server"
database="$name-db"
proxy="$name-proxy"
network="$name-net"
username="admin"
password='TestPass!2026'
other=""
expect=""

cleanup() {
  docker rm -fv "$name" "$database" "$proxy" >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null 2>&1 || true
}
trap cleanup EXIT
trap 'cleanup; exit 130' INT TERM
cleanup

wait_for() {
  local url="$1" tries="${2:-60}" gap="${3:-3}"
  echo -n "Waiting for $server"
  for _ in $(seq 1 "$tries"); do
    if curl -fsS --max-time 10 -o /dev/null "$url" 2>/dev/null; then
      echo " - ready"
      return 0
    fi
    echo -n "."
    sleep "$gap"
  done
  echo
  echo "::error::$server did not become ready"
  docker logs --tail 50 "$name"
  return 1
}

case "$server" in
nextcloud)
  docker run -d --name "$name" -p 127.0.0.1:8080:80 \
    -e SQLITE_DATABASE=nextcloud \
    -e NEXTCLOUD_ADMIN_USER="$username" \
    -e NEXTCLOUD_ADMIN_PASSWORD="$password" \
    -e NEXTCLOUD_TRUSTED_DOMAINS=localhost \
    "nextcloud:$tag" >/dev/null
  echo -n "Waiting for nextcloud to finish installing"
  for _ in $(seq 1 60); do
    if grep -q '"installed":true' < <(curl -fsS --max-time 10 http://localhost:8080/status.php 2>/dev/null); then
      echo " - ready"
      break
    fi
    echo -n "."
    sleep 5
  done
  grep -q '"installed":true' < <(curl -fsS --max-time 10 http://localhost:8080/status.php 2>/dev/null) || {
    echo "::error::Nextcloud did not finish installing"
    docker logs --tail 50 "$name"
    exit 1
  }
  other="other"
  docker exec -u www-data -e OC_PASS="$password" "$name" \
    php occ user:add --password-from-env "$other" >/dev/null
  # Nextcloud 34 allows 20 shares an hour, fewer than the tests make
  docker exec -u www-data "$name" \
    php occ config:app:set dav rateLimitShareAddressbookOrCalendar --value=1000 --type=integer >/dev/null
  for account in "$username" "$other"; do
    docker exec -u www-data "$name" \
      php occ user:setting "$account" settings email "$account@example.com" >/dev/null
  done
  url="http://localhost:8080/remote.php/dav"
  expect="scheduling,email,inbox,delivery,replies,busy,others_busy,journal,sharing,share_email,share_alias,delegation"
  ;;

radicale)
  # The default image runs with "auth type = none", which accepts any login
  docker run -d --name "$name" -p 127.0.0.1:5232:5232 \
    "tomsquest/docker-radicale:$tag" >/dev/null
  wait_for http://localhost:5232/ 40 2
  other="other"
  url="http://localhost:5232/"
  expect="busy,journal"
  ;;

baikal)
  docker run -d --name "$name" -p 127.0.0.1:8082:80 "ckulka/baikal:$tag" >/dev/null
  wait_for http://localhost:8082/ 40 2
  # Baikal has only an install wizard, so this seeds it through php; only the nginx image has sqlite3.
  # Only the second account has an email: with one on the account, sabre/dav answers 500 when deleting an event with it as attendee but no organizer.
  other="other"
  docker exec -i -e BAIKAL_USER="$username" -e BAIKAL_OTHER="$other" \
    -e BAIKAL_PASSWORD="$password" "$name" php >/dev/null <<'PHP'
<?php
$root = "/var/www/baikal";
require "$root/Core/Distrib.php";
$user = getenv("BAIKAL_USER");
$password = getenv("BAIKAL_PASSWORD");
$file = "$root/Specific/db/db.sqlite";

@mkdir(dirname($file), 0770, true);
@unlink($file);
$db = new PDO("sqlite:$file");
$db->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
// The schema is one file of statements; Baikal's own installer splits it too.
foreach (explode(";", file_get_contents("$root/Core/Resources/Db/SQLite/db.sql")) as $query) {
    if (trim($query) !== "") {
        $db->exec($query);
    }
}
// digesta1 is what both the Digest and the Basic backend compare against.
// The proxy principals are what Baikal's own user form adds beside an account.
foreach ([$user, getenv("BAIKAL_OTHER")] as $account) {
    $db->prepare("INSERT INTO users (username, digesta1) VALUES (?, ?)")
        ->execute([$account, md5("$account:BaikalDAV:$password")]);
    foreach (["", "/calendar-proxy-read", "/calendar-proxy-write"] as $suffix) {
        $main = $suffix === "";
        $email = $main && $account === getenv("BAIKAL_OTHER") ? "$account@example.com" : null;
        $db->prepare("INSERT INTO principals (uri, displayname, email) VALUES (?, ?, ?)")
            ->execute(["principals/$account$suffix", $main ? $account : null, $email]);
    }
}

file_put_contents("$root/config/baikal.yaml", implode("\n", [
    "system:",
    "    configured_version: '" . BAIKAL_VERSION . "'",
    "    timezone: UTC",
    "    card_enabled: true",
    "    cal_enabled: true",
    "    dav_auth_type: Digest",
    "    admin_passwordhash: " . hash("sha256", "admin:BaikalDAV:$password"),
    "    auth_realm: BaikalDAV",
    "    base_uri: ''",
    "database:",
    "    backend: sqlite",
    "    sqlite_file: $file",
    "",
]));

// The apache and nginx variants serve as different users, and Baikal needs its config writable.
$owner = stat("$root/html");
foreach ([$file, dirname($file), "$root/config/baikal.yaml"] as $path) {
    chown($path, $owner["uid"]);
    chgrp($path, $owner["gid"]);
}
PHP
  url="http://localhost:8082/dav.php/"
  expect="scheduling,busy,journal,sharing,share_email,delegation"
  ;;

sogo)
  # mailcow publishes no latest tag.
  if [[ $tag == latest ]]; then
    token=$(curl -fsS --retry 3 --max-time 30 "https://ghcr.io/token?scope=repository:mailcow/sogo:pull" | jq -r .token)
    tag=$(curl -fsS --retry 3 --max-time 30 -H "Authorization: Bearer $token" \
      "https://ghcr.io/v2/mailcow/sogo/tags/list?n=1000" |
      jq -r '.tags[] | select(test("^[0-9]+[.][0-9]+[.][0-9]+-[0-9]+$"))' | sort -V | tail -n 1)
    [[ -n $tag ]] || {
      echo "::error::could not resolve the newest SOGo image"
      exit 1
    }
  fi
  docker network create "$network" >/dev/null
  docker run -d --name "$database" --network "$network" \
    -e MARIADB_RANDOM_ROOT_PASSWORD=yes \
    -e MARIADB_DATABASE=sogo \
    -e MARIADB_USER=sogo \
    -e MARIADB_PASSWORD="$password" \
    mariadb:11 >/dev/null
  # Over tcp: the entrypoint's temporary server listens on the socket before the account exists.
  sql=(docker exec -e MYSQL_PWD="$password" "$database" mariadb -h 127.0.0.1 -usogo sogo -e)
  echo -n "Waiting for the sogo database"
  for _ in $(seq 1 60); do
    if "${sql[@]}" "SELECT 1" >/dev/null 2>&1; then
      echo " - ready"
      break
    fi
    echo -n "."
    sleep 2
  done
  "${sql[@]}" "SELECT 1" >/dev/null 2>&1 || {
    echo "::error::the sogo database did not come up"
    docker logs --tail 50 "$database"
    exit 1
  }
  # SOGo's sql user source expects this table and these column names but never creates them.
  other="other"
  "${sql[@]}" "
      CREATE TABLE sogo_users (
        c_uid varchar(64) PRIMARY KEY,
        c_name varchar(64) NOT NULL,
        c_password varchar(64) NOT NULL,
        c_cn varchar(128),
        mail varchar(128));
      INSERT INTO sogo_users VALUES
        ('$username', '$username', MD5('$password'), '$username', '$username@example.com'),
        ('$other', '$other', MD5('$password'), '$other', '$other@example.com');"
  source="mysql://sogo:$password@$database:3306/sogo"
  # Mail is off, or SOGo contacts IMAP and SMTP on every write.
  config="{
    SOGoProfileURL = \"$source/sogo_user_profile\";
    OCSFolderInfoURL = \"$source/sogo_folder_info\";
    OCSSessionsFolderURL = \"$source/sogo_sessions_folder\";
    SOGoUserSources = ({
      type = sql;
      id = directory;
      viewURL = \"$source/sogo_users\";
      canAuthenticate = YES;
      isAddressBook = YES;
      userPasswordAlgorithm = md5;
    });
    SOGoTimeZone = UTC;
    SOGoLanguage = English;
    SOGoMailDomain = \"example.com\";
    SOGoEnableEMailAlarms = NO;
    SOGoAppointmentSendEMailNotifications = NO;
    SOGoACLsSendEMailNotifications = NO;
    SOGoFoldersSendEMailNotifications = NO;
    WOWorkersCount = 3;
  }"
  # The image's own entrypoint waits for the other containers of mailcow.
  docker run -d --name "$name" --network "$network" \
    -e CONFIG="$config" --entrypoint sh "ghcr.io/mailcow/sogo:$tag" -c \
    'mkdir -p /etc/sogo && printenv CONFIG > /etc/sogo/sogo.conf &&
      exec gosu sogo sogod -WONoDetach YES -WOLogFile - -WOPort 0.0.0.0:20000 -WOPidFile /tmp/sogo.pid' >/dev/null
  # SOGo closes a connection after an error without saying so, which the web server in front of it hides.
  docker run -d --name "$proxy" --network "$network" -p 127.0.0.1:8084:80 nginx:1-alpine sh -c \
    "echo 'server { listen 80; client_max_body_size 0; location / { proxy_pass http://$name:20000; proxy_set_header Host \$http_host; } }' \
      > /etc/nginx/conf.d/default.conf && exec nginx -g 'daemon off;'" >/dev/null
  url="http://localhost:8084/SOGo/dav/"
  echo -n "Waiting for sogo to accept the seeded account"
  for _ in $(seq 1 40); do
    if curl -fsS --max-time 10 -o /dev/null -u "$username:$password" \
      -X PROPFIND -H "Depth: 0" "$url" 2>/dev/null; then
      echo " - ready"
      break
    fi
    echo -n "."
    sleep 3
  done
  curl -fsS --max-time 10 -o /dev/null -u "$username:$password" -X PROPFIND -H "Depth: 0" "$url" || {
    echo "::error::sogo did not accept the seeded account"
    docker logs --tail 50 "$name"
    exit 1
  }
  expect="scheduling,email,delivery,delegation"
  ;;

*)
  echo "unknown server: $server (known: baikal, nextcloud, radicale, sogo)"
  exit 2
  ;;
esac

cd "$root"
pytest="$root/.venv/bin/pytest"
[[ -x $pytest ]] || pytest=pytest
set +e
CALDAV_URL="$url" CALDAV_USERNAME="$username" CALDAV_PASSWORD="$password" \
  CALDAV_OTHER_USERNAME="$other" CALDAV_EXPECT="$expect" "$pytest" -m live "$@"
status=$?
set -e
if [[ $status -ne 0 ]]; then
  echo "::group::$server logs"
  docker logs --tail 100 "$name" || true
  echo "::endgroup::"
fi
exit "$status"
