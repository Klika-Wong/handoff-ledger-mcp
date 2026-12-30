import json,platform,sys,subprocess
from pathlib import Path
from multichat_probe import launch_times
builds=[subprocess.check_output([p,"-c","from importlib.metadata import version;import platform;print(platform.python_version(),version('mcp'),version('handoff-ledger-mcp'))"],text=True).strip() for p in sys.argv[1:3]]
paths=list(map(Path,sys.argv[1:3]))
print("BUILDS",json.dumps(builds))
result=dict(platform=platform.platform(),builds=builds,abba=[])
for block in range(25):
    for idx in ((0,1,1,0) if block%2==0 else (1,0,0,1)):
        item=dict(build_index=idx,cold=launch_times(paths[idx],1))
        result["abba"].append(item)
        print('SAMPLE',json.dumps([idx,item['cold']['launch']['samples'][0]]),flush=True)
        Path(sys.argv[3]).write_text(json.dumps(result))
    print(block+1,flush=True)