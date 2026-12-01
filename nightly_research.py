"""Run existing bounded research and refresh local reports. No network or orders."""
import argparse, subprocess, sys
from datetime import datetime
from pathlib import Path
ROOT=Path(__file__).resolve().parent
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--trials',type=int,default=30);p.add_argument('--minutes',type=float,default=90);a=p.parse_args()
    if a.trials<1 or a.minutes<=0:p.error('Positive limits required')
    logs=ROOT/'logs';logs.mkdir(exist_ok=True)
    with (logs/('research_'+datetime.now().strftime('%Y%m%d_%H%M%S')+'.log')).open('a',encoding='utf-8') as f:
        def run(script,*args):
            f.write('\nSTART '+script+' '+datetime.now().isoformat()+'\n');f.flush()
            rc=subprocess.run([sys.executable,'-u',str(ROOT/script),*args],cwd=ROOT,stdout=f,stderr=subprocess.STDOUT).returncode
            f.write(f'END {script}: {rc}\n');f.flush();return rc
        rc=run('autonomous_research_controller.py','--trials',str(a.trials),'--minutes',str(a.minutes))
        if rc:raise SystemExit(rc)
        raise SystemExit(run('profitability_matrix.py'))
