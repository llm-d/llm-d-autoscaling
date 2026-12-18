#!/usr/bin/env python3
"""Replay frozen capacity-study trials and verify request and controller digests."""
import argparse
import csv
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
from statistics import mean, quantiles
from math import fsum
import random
import subprocess

HERE=Path(__file__).resolve().parent
SAMPLE=re.compile(r'decode-research t=(\d+) ready=(\d+) loading=(\d+) running=(\d+) inflight=(\d+) waiting=(\d+) kv=([0-9.]+)')

def summarize(requests,samples):
    successful=[r for r in requests if r['fate']=='completed' and r['e2e_us']<=311e6]
    met=sum(r['ttft_us']<=2e6 and r['tpot_us']<=50000 for r in successful)
    return dict(offered=len(requests),failed=len(requests)-len(successful),met=met,slo=met/len(requests),
        cost=sum((t[1]+t[2])*15 for t in samples[:-1]),
        ttft_p95=quantiles([r['ttft_us']/1000 for r in successful],n=100,method='inclusive')[94],
        tpot_p95=quantiles([r['tpot_us']/1000 for r in successful],n=100,method='inclusive')[94],
        fingerprint=hashlib.sha256(json.dumps(sorted((r['id'],r['arrival_us']) for r in requests)).encode()).hexdigest())

def audit(config):
    cal_seeds=set(config['design']['cal_seeds']);eval_seeds=set(config['design']['eval_seeds'])
    assert not cal_seeds & eval_seeds
    for cap in config['design']['capacities']:
        scores={}
        for arm in ('kv','running','inflight'):
            grid=config['design']['kv_grid'] if arm=='kv' else config['design']['count_grid_overrides'].get(f'{cap}/{arm}',config['design']['count_grids'][str(cap)])
            scores[arm]=[]
            for target in grid:
                trials=[t for t in config['trials'] if t['capacity']==cap and t['label'].startswith('cal/') and t['arm']==arm and t['target']==target]
                assert len(trials)==18
                assert {(t['label'],t['seed']) for t in trials}=={(f'cal/{profile}',seed) for profile in ('prefill','balanced','decode','shared','memory','blend') for seed in cal_seeds}
                assert {t['seed'] for t in trials}==cal_seeds
                rows=[t['summary'] for t in trials]
                scores[arm].append(dict(target=target,cost=mean(r['cost'] for r in rows),failure_rate=mean(r['failed']/r['offered'] for r in rows),slo=mean(r['slo'] for r in rows)))
            assert scores[arm]==config['calibration'][str(cap)]['scores'][arm]
            feasible=[r for r in scores[arm] if r['cost']<=config['design']['budget_replica_s']]
            chosen=min(feasible,key=lambda r:(r['failure_rate'],-r['slo'],r['cost'],-r['target']))['target']
            assert chosen==config['calibration'][str(cap)]['targets']['higher'][arm]
    identities=set();pairs={}
    for t in config['trials']:
        key=(t['capacity'],t['label'],t['seed'],t['arm'],t['target'],t['startup_s'])
        assert key not in identities
        identities.add(key)
        pair=(t['label'],t['seed'])
        evidence=(t['workload'],t['summary']['fingerprint'])
        assert pairs.setdefault(pair,evidence)==evidence
        policy=config['policies'][t['policy']]
        analyzer=policy['autoscaler']['analyzer']
        assert analyzer==dict(kind='threshold',signal={'kv':'kv_utilization','running':'running','inflight':'in_flight'}[t['arm']],target=t['target'],min_replicas=1)
        assert policy['instance_lifecycle']['loading_delay']=={'mean':t['startup_s']}
    for cap in config['design']['capacities']:
        selected=config['calibration'][str(cap)]['targets']['higher']
        arms={(arm,target) for targets in (config['design']['fixed'],selected) for arm,target in targets.items()}
        expected={(cap,f'eval/{profile}',seed,arm,target,cold) for profile in config['design']['profiles'] for seed in eval_seeds for arm,target in arms for cold in config['design']['startups']}
        assert {key for key in identities if key[0]==cap and key[1].startswith('eval/')}==expected
    print('Calibration selections, disjoint seed coverage, pure-signal policies and cross-capacity pairing verified')

def replay(binary,output,config,trial):
    tag=f"{trial['capacity']}/{trial['label']}/{trial['startup_s']}s/{trial['seed']}/{trial['arm']}-{trial['target']:g}"
    folder=output/tag
    folder.mkdir(parents=True,exist_ok=False)
    for name,key in (('workload','workloads'),('policy','policies')):
        (folder/f'{name}.json').write_text(json.dumps(config[key][trial[name]]))
    scenario=config['scenario'].replace('max_num_seqs: 64',f"max_num_seqs: {trial['capacity']}")
    (folder/'scenario.yaml').write_text(scenario)
    with (folder/'result.json').open('w+') as result,(folder/'controller.log').open('w+') as log:
        subprocess.run([str(binary),'run','--scenario','scenario.yaml','--scenarios',str(folder),
            '--policy-config',str(folder/'policy.json'),'--workload-spec',str(folder/'workload.json'),
            '--num-instances','1','--seed',str(trial['seed']),'--horizon','900000000','--num-requests','50000',
            '--timeout','311','--slo-ttft','standard=2s','--slo-itl','standard=50ms','--log','info',
            '--server-series-interval-s','15'],stdout=result,stderr=log,check=True)
        result.seek(0);log.seek(0)
        native=json.load(result);requests=native['request_rows']
        samples=[list(map(float,t)) for t in SAMPLE.findall(log.read())]
    assert native['input']['deployment']['pools'][0]['engine']['max_num_seqs']==trial['capacity']
    digest=hashlib.sha256(json.dumps([requests,samples],sort_keys=True,separators=(',',':')).encode()).hexdigest()
    assert [t[0] for t in samples]==list(range(0,900000001,15000000))
    assert digest==trial['sha256'],f'{tag}: ledger/controller mismatch'
    assert summarize(requests,samples)==trial['summary'],f'{tag}: summary mismatch'
    return tag

def paired_json(payload):
    sections = []
    for key, values in payload.items():
        records = ',\n'.join('    '+json.dumps(v, separators=(',', ':')) for v in values)
        sections.append('  '+json.dumps(key)+': [\n'+records+'\n  ]')
    return '{\n'+',\n'.join(sections)+'\n}\n'


def report(config, output):
    output.mkdir(parents=True, exist_ok=False)
    seeds = config['design']['eval_seeds']
    metrics = {'failure_pct': lambda r: 100*r['failed']/r['offered'],
               'joint_slo_pct': lambda r: 100*r['slo'], 'replica_s': lambda r: r['cost'],
               'ttft_p95_ms': lambda r: r['ttft_p95'], 'tpot_p95_ms': lambda r: r['tpot_p95']}
    def paired(values):
        rng = random.Random(1595)
        draws = [fsum(rng.choices(values, k=len(values)))/len(values) for _ in range(5000)]
        ci = quantiles(draws, n=40, method='inclusive')
        return dict(mean=mean(values), ci95=[ci[0], ci[-1]], seed_differences=values)
    sets = {}; rows = []; contrasts = []; changes = []
    for cap in config['design']['capacities']:
        targets = {'fixed': config['design']['fixed'],
                   'calibrated': config['calibration'][str(cap)]['targets']['higher']}
        for regime, arms in targets.items():
            for cold in config['design']['startups']:
                for profile in config['design']['profiles']:
                    for arm, target in arms.items():
                        samples = {t['seed']: t['summary'] for t in config['trials'] if
                            t['capacity']==cap and t['label']==f'eval/{profile}' and
                            t['startup_s']==cold and t['arm']==arm and t['target']==target}
                        sets[cap, regime, cold, profile, arm] = samples
                        rows.append(dict(capacity=cap, regime=regime, startup_s=cold, workload=profile,
                            arm=arm, target=target, offers=sum(r['offered'] for r in samples.values()),
                            failures=sum(r['failed'] for r in samples.values()),
                            **{k: mean(f(r) for r in samples.values()) for k, f in metrics.items()}))
    for (cap, regime, cold, profile, arm), a in sets.items():
        if arm=='kv': continue
        for baseline in ('kv', 'running') if arm=='inflight' else ('kv',):
            b = sets[cap, regime, cold, profile, baseline]
            contrasts.append(dict(capacity=cap, regime=regime, startup_s=cold, workload=profile,
                arm=arm, baseline=baseline,
                **{k: paired([f(a[s])-f(b[s]) for s in seeds]) for k, f in metrics.items()}))
    for cap in (32, 128):
        for regime in ('fixed', 'calibrated'):
            for cold in config['design']['startups']:
                for profile in config['design']['profiles']:
                    for arm in ('running', 'inflight'):
                        a, b = sets[cap, regime, cold, profile, arm], sets[cap, regime, cold, profile, 'kv']
                        x, y = sets[64, regime, cold, profile, arm], sets[64, regime, cold, profile, 'kv']
                        changes.append(dict(capacity=cap, regime=regime, startup_s=cold, workload=profile,
                            arm=arm, baseline_capacity=64,
                            **{k: paired([f(a[s])-f(b[s])-f(x[s])+f(y[s]) for s in seeds]) for k, f in metrics.items()}))
    with (output/'capacity-results.csv').open('w') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader(); writer.writerows(rows)
    (output/'capacity-paired.json').write_text(paired_json(dict(contrasts=contrasts, capacity_changes=changes)))
    print('Regenerated', len(rows), 'cells,', len(contrasts), 'paired contrasts and', len(changes), 'capacity-change contrasts')


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('mode',choices=['audit','report','replay'])
    cli.add_argument('--binary',type=Path)
    cli.add_argument('--output',type=Path)
    cli.add_argument('--capacity',type=int,choices=[32,64,128])
    cli.add_argument('--stage',choices=['cal','eval'])
    cli.add_argument('--workload',choices=['shared','memory','overload','prefill','balanced','decode','blend'])
    cli.add_argument('--seed',type=int)
    cli.add_argument('--startup',type=int,choices=[30,120])
    cli.add_argument('--arm',choices=['kv','running','inflight'])
    cli.add_argument('--target',type=float)
    cli.add_argument('--workers',type=int,default=2)
    args=cli.parse_args()
    config=json.loads((HERE/'capacity-frozen.json').read_text())
    audit(config)
    if args.mode=='audit':return
    if args.mode=='report':
        if not args.output:cli.error('report requires --output')
        report(config,args.output.resolve())
        return
    if not args.binary or not args.output:cli.error('replay requires --binary and --output')
    trials=[t for t in config['trials'] if
        (args.capacity is None or t['capacity']==args.capacity) and
        (args.stage is None or t['label'].split('/')[0]==args.stage) and
        (args.workload is None or t['label'].split('/')[1]==args.workload) and
        (args.seed is None or t['seed']==args.seed) and
        (args.startup is None or t['startup_s']==args.startup) and
        (args.arm is None or t['arm']==args.arm) and
        (args.target is None or t['target']==args.target)]
    if not trials:cli.error('no matching trials')
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for tag in pool.map(lambda t:replay(args.binary.resolve(),args.output.resolve(),config,t),trials):
            print('Exact ledger/controller/summary match:',tag,flush=True)
if __name__=='__main__':main()
