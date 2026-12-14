"""Execute one host action for method transfer, modifying scheduling metadata without writing candidate source."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def read(path):return json.loads(Path(path).read_bytes())
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',type=Path,required=True)
    p.add_argument('action',choices=['generate','preflight','evaluate','pair'])
    p.add_argument('--invocation');p.add_argument('--max-turns',type=int,default=0)
    p.add_argument('--generation-timeout',type=int,default=0)
    p.add_argument('--port',type=int,default=19696);p.add_argument('--case')
    a=p.parse_args();c=read(a.config);run=Path(c['run_directory']);package=Path(c['package'])
    workspace=run/'workspace';source=workspace/'candidate.py'
    env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1')
    tools=Path(__file__).parent
    if a.action=='generate':
        assert a.invocation
        c['active_source']='candidate.py' if source.exists() else 'starter.py'
        a.config.write_text(json.dumps(c,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
        command=[sys.executable,str(tools/'agent_runner.py'),'--config',str(a.config),
            '--model-settings',str(run/'model-settings.json'),'--invocation',a.invocation,
            '--max-turns',str(a.max_turns),'--generation-timeout',str(a.generation_timeout)]
    else:
        digest=sha(source)
        # Tools receive absolute paths: a relative --source would resolve against
        # the action's own working directory, not the caller's.
        source=source.resolve();review=run/'source-reviews'/(digest+'.json')
        assert review.exists(),'Missing read-only review record for current source'
        backend=str(c.get('backend') or 'ascend').lower()
        native = backend in {'nvidia','dcu'}
        if a.action=='preflight':
            module='native_preflight.py' if native else 'agent_tools.py'
            if native:
                command=[sys.executable,str(tools/module),'--config',str(a.config),'--source',str(source)]
            else:
                command=[sys.executable,str(tools/module),'--config',str(a.config),'preflight','--source',str(source)]
        elif a.action=='evaluate':
            module='native_evaluate.py' if native else 'evaluate.py'
            if native:
                command=[sys.executable,str(tools/module),'--config',str(a.config),
                    '--source',str(source),'--review',str(review)]
            else:
                command=[sys.executable,str(tools/module),'--config',str(a.config),
                    '--source',str(source),'--review',str(review),'--port',str(a.port)]
        else:
            assert not native,'pair is not available on the '+backend+' native path; collect vendor profiler evidence separately'
            assert a.case
            command=[sys.executable,str(tools/'collect_pair.py'),'--config',str(a.config),
                '--source',str(source),'--case',a.case,'--output',str(run/('paired-'+digest[:12]+'-'+a.case))]
    subprocess.run(command,env=env,check=True)
    if a.action=='evaluate':
        formal=run/('formal-'+digest[:12]);feedback=formal/'performance-feedback.json'
        assert read(feedback)['result']['source_sha256']==digest
        shutil.copyfile(feedback,workspace/'performance-feedback.json')
        c['active_source']='candidate.py';a.config.write_text(json.dumps(c,ensure_ascii=False,indent=2)+'\n',encoding='utf8')


if __name__=='__main__':main()
