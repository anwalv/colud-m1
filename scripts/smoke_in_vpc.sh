#!/bin/bash
# Одноразовий smoke-тест кластера ЗСЕРЕДИНИ VPC (запускається як user data окремого EC2).
# Результат кладеться в s3://__BUCKET__/smoke/<час>.txt, після чого інстанс вимикається
# і термінується (instance-initiated-shutdown-behavior=terminate).
B="http://__COORDINATOR_IP__:8080"
OUT=/tmp/smoke.txt
say() { echo "$*" | tee -a $OUT; }
j() { curl -s -m 5 -o /tmp/r -w '%{http_code}' "$@"; echo " $(head -c 300 /tmp/r)"; }
sleep 5
say "health: $(j $B/health)"
say "shards: $(j $B/cluster/shards)"
say "create table: $(j -X POST $B/tables -H 'content-type: application/json' -d '{"name":"smoke","partition_key":"key"}')"
ok=0; for i in $(seq 1 1000); do c=$(curl -s -m 5 -o /dev/null -w '%{http_code}' -X PUT $B/tables/smoke/items/user$i -H 'content-type: application/json' -d "{\"i\":$i}"); case $c in 200|201) ok=$((ok+1));; esac; done
say "PUT 1000 keys, ok: $ok"
rd=0; for i in $(seq 1 1000); do c=$(curl -s -m 5 -o /dev/null -w '%{http_code}' $B/tables/smoke/items/user$i); [ "$c" = 200 ] && rd=$((rd+1)); done
say "GET 1000 keys, ok: $rd"
say "stats: $(j $B/cluster/stats)"
say "locate user42: $(j "$B/cluster/locate?table=smoke&pk=user42")"
say "HEAD user1: $(curl -s -m 5 -o /dev/null -w '%{http_code}' -I $B/tables/smoke/items/user1)"
say "DELETE user1: $(j -X DELETE $B/tables/smoke/items/user1)"
say "GET deleted: $(j $B/tables/smoke/items/user1)"
say "docs: $(curl -s -m 5 -o /dev/null -w '%{http_code}' $B/docs)"
say "DONE"
aws s3 cp $OUT s3://__BUCKET__/smoke/$(date -u +%Y%m%dT%H%M%SZ).txt
shutdown -h now
