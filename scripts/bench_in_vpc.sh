#!/bin/bash
# Одноразовий YCSB-бенчмарк кластера ЗСЕРЕДИНИ VPC (user data окремого EC2 у публічній підмережі:
# інтернет потрібен, щоб поставити JDK і взяти YCSB core з Maven Central).
# Результати: s3://__BUCKET__/bench/__RUN_ID__/, наприкінці маркер DONE (або FAILED), потім shutdown.
B="http://__COORDINATOR_IP__:8080"
S3="s3://__BUCKET__/bench/__RUN_ID__"
THREADS="__THREADS__"
W=/opt/bench
mkdir -p $W/lib $W/classes $W/out && cd $W
exec > >(tee -a $W/out/bench.log) 2>&1
finish() { aws s3 cp --recursive $W/out $S3/; echo "$1" | aws s3 cp - $S3/$1; shutdown -h now; exit 0; }
trap 'finish FAILED' ERR
set -eE -x

dnf install -y -q java-17-amazon-corretto-devel
M=https://repo1.maven.org/maven2
for j in site/ycsb/core/0.17.0/core-0.17.0.jar \
         org/hdrhistogram/HdrHistogram/2.1.4/HdrHistogram-2.1.4.jar \
         org/apache/htrace/htrace-core4/4.1.0-incubating/htrace-core4-4.1.0-incubating.jar \
         org/codehaus/jackson/jackson-core-asl/1.9.4/jackson-core-asl-1.9.4.jar \
         org/codehaus/jackson/jackson-mapper-asl/1.9.4/jackson-mapper-asl-1.9.4.jar; do
  curl -sSf -o lib/$(basename $j) $M/$j
done
aws s3 cp --recursive s3://__BUCKET__/bench-src/ src/
javac -d classes -cp "lib/*" src/ycsb/src/kvstore/KvStoreClient.java

{ echo "client: $(curl -s -H "X-aws-ec2-metadata-token: $(curl -s -X PUT http://169.254.169.254/latest/api/token -H 'X-aws-ec2-metadata-token-ttl-seconds: 60')" http://169.254.169.254/latest/meta-data/instance-type)";
  echo "nproc: $(nproc)"; java -version 2>&1 | head -1; echo "date: $(date -u +%FT%TZ)"; } > out/env.txt
curl -s $B/cluster/shards > out/shards-before.json

ycsb() { java -cp "classes:lib/*" site.ycsb.Client "$@" -db kvstore.KvStoreClient -p kv.url=$B; }

# Load: 100 000 записів по 10 полів x 100 байт (~1 KB значення).
ycsb -load -P src/workloads/workloada -p maxexecutiontime=0 -p core_workload_insertion_retry_limit=5 -p core_workload_insertion_retry_interval=1 -threads 32 -s > out/load.txt
curl -s $B/cluster/stats > out/stats-after-load.json

for wl in a c; do
  for t in $THREADS; do
    ycsb -t -P src/workloads/workload$wl -threads $t -s > out/run-$wl-t$t.txt
  done
done
curl -s $B/cluster/stats > out/stats-after-run.json
trap - ERR
finish DONE
