"""Export Phase 11 figures to PNG and vector SVG for the Prism report.

Charts use only results from evaluation.py. No empirical transport data.
"""
from __future__ import annotations
import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

ROOT=Path(__file__).resolve().parent

def plot_all(directory: Path) -> list[Path]:
    summary=json.loads((directory/'evaluation_summary.json').read_text(encoding='utf-8'))
    with (directory/'evaluation_runs.csv').open(encoding='utf-8',newline='') as fh:
        rows=list(csv.DictReader(fh))
    if not rows: raise ValueError('No evaluation scenarios')
    outputs=[]
    def save(fig,base):
        fig.tight_layout()
        for ext in ('png','svg'):
            p=directory/(base+'.'+ext)
            fig.savefig(p,dpi=190,bbox_inches='tight')
            outputs.append(p)
        plt.close(fig)

    keys=['first_bus_connection_rate_pct','connection_success_rate_pct','on_time_for_0930_pct']
    names=['First bus captured','Any known connection','Campus arrival by 09:30']
    b=[summary['baseline'][k] for k in keys]
    m=[summary['mobilink'][k] for k in keys]
    fig,ax=plt.subplots(figsize=(9,4.6))
    xx=range(len(names)); width=0.37
    ax.bar([x-width/2 for x in xx],b,width,label='Fixed schedule')
    ax.bar([x+width/2 for x in xx],m,width,label='MobiLink')
    ax.set_xticks(list(xx),names)
    ax.set_ylabel('Scenarios (%)')
    ax.set_ylim(0,105)
    ax.set_title(f'Synthetic paired evaluation · n={summary["scenarios"]} · seed={summary["seed"]}')
    ax.legend()
    ax.grid(axis='y',alpha=.2)
    save(fig,'comparison_rates')

    fig,ax=plt.subplots(figsize=(7.4,4.2))
    wait_means=[summary['baseline']['mean_wait_minutes'],summary['mobilink']['mean_wait_minutes']]
    ax.bar(['Fixed schedule','MobiLink'], [v if v is not None else 0 for v in wait_means])
    ax.set_ylabel('Mean time at bus stop (minutes)')
    ax.set_title('Only scenarios with a known onward bus')
    if any(v is None for v in wait_means):
        ax.text(0.5,0.6,'Some journeys have no known onward service',transform=ax.transAxes,
                ha='center',va='center',fontsize=10)
    ax.grid(axis='y',alpha=.2)
    save(fig,'waiting_time')

    bins=defaultdict(list)
    for r in rows:
        bins[int(r['train_delay_seconds'])//60].append(r)
    values=sorted(bins)
    first_baseline=[100*sum(x['baseline_bus']=='OBU_1' for x in bins[d])/len(bins[d]) for d in values]
    first_mobi=[100*sum(x['mobilink_bus']=='OBU_1' for x in bins[d])/len(bins[d]) for d in values]
    fig,ax=plt.subplots(figsize=(8.5,4.5))
    ax.plot(values,first_baseline,marker='o',label='Fixed schedule')
    ax.plot(values,first_mobi,marker='o',label='MobiLink')
    ax.set_xlabel('Train delay (minutes, simulated)')
    ax.set_ylabel('First-bus connection rate (%)')
    ax.set_ylim(0,105)
    ax.set_title('Effect of train delay on the first connection')
    ax.legend();ax.grid(alpha=.2)
    save(fig,'delay_sensitivity')

    outcomes=['NOT_REQUESTED','APPROVED','REJECTED','SILENT']
    fig,ax=plt.subplots(figsize=(7.4,4.3))
    counts=[sum(r['operator_decision']==x for r in rows) for x in outcomes]
    ax.bar(['No request','Approved','Rejected','No reply'],counts)
    ax.set_ylabel('Scenarios (count)')
    ax.set_title('Hold request outcomes (synthetic operator behaviour)')
    ax.grid(axis='y',alpha=.2)
    save(fig,'hold_outcomes')
    return outputs

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--results',type=Path,default=ROOT/'results')
    args=p.parse_args()
    print('\n'.join(str(p) for p in plot_all(args.results)))
