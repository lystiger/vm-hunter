#!/usr/bin/env bash
# arm.sh <name> <limit>  : fresh n8n data dir, import+activate spike, run 80 s, dump staticData and execution count.
set -u
S=$(cd "$(dirname "$0")" && pwd); A=$S/arm-$1; rm -rf $A; mkdir -p $A/data; chmod 777 $A/data
IMG=n8nio/n8n:1.123.87
run() { docker run --rm --network none -u node -v $A/data:/home/node/.n8n -v $S/wf:/wf:ro -e N8N_DIAGNOSTICS_ENABLED=false -e N8N_VERSION_NOTIFICATIONS_ENABLED=false -e N8N_CONCURRENCY_PRODUCTION_LIMIT=$2 -e EXECUTIONS_DATA_SAVE_ON_SUCCESS=all "$@"; }
run_() { local l=$1; shift; docker run --rm --network none -v $A/data:/home/node/.n8n -v $S/wf:/wf:ro -e N8N_DIAGNOSTICS_ENABLED=false -e N8N_VERSION_NOTIFICATIONS_ENABLED=false -e N8N_CONCURRENCY_PRODUCTION_LIMIT=$l $IMG "$@"; }
run_ $2 import:workflow --input=/wf/spike.json >$A/import.log 2>&1
run_ $2 update:workflow --id=spikeOverlap01 --active=true >>$A/import.log 2>&1
docker run --rm --network none --name spike-$1 -v $A/data:/home/node/.n8n -e N8N_DIAGNOSTICS_ENABLED=false -e N8N_VERSION_NOTIFICATIONS_ENABLED=false -e N8N_CONCURRENCY_PRODUCTION_LIMIT=$2 --entrypoint sh $IMG -c 'timeout -s INT 80 n8n start' >$A/start.log 2>&1
python3 - "$A/data/database.sqlite" <<'P'
import sqlite3,sys,json
c=sqlite3.connect(sys.argv[1])
sd=c.execute("select staticData from workflow_entity where id='spikeOverlap01'").fetchone()[0]
sd=json.loads(sd) if sd else {}
log=sd.get('global',{}).get('log',[])
ex=c.execute("select status,count(*) from execution_entity group by status").fetchall()
seen=[e['seen'] for e in log]
print('executions by status:',ex)
print('counter:',sd.get('global',{}).get('counter'),' log entries:',len(log))
print('seen sequence:',seen)
dups=len(seen)-len(set(seen))
ov=sum(1 for a,b in zip(log,log[1:]) if b['start']<a['end'])
print('duplicate seen values (lost updates):',dups,' overlapping logged runs:',ov)
P
