import os, shutil, sys, traceback
from pathlib import Path
ROOT = Path('/tmp/her-suite-probe')
if ROOT.exists(): shutil.rmtree(ROOT)
(ROOT/'data'/'plugins').mkdir(parents=True)
shutil.copytree('suite/astrbot_plugin_her_suite', ROOT/'data'/'plugins'/'astrbot_plugin_her_suite')
os.environ['ASTRBOT_ROOT'] = str(ROOT)
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
sys.path.insert(0, '/root/astrbot-venv/lib/python3.12/site-packages')
from astrbot.api.star import Star
from astrbot.core.star.star import star_map
import importlib
names = sorted(p.name for p in (ROOT/'data'/'plugins'/'astrbot_plugin_her_suite'/'vendored').iterdir() if p.is_dir())
ok=[]; bad=[]
for n in names:
    mod = f'data.plugins.astrbot_plugin_her_suite.vendored.{n}.main'
    try:
        m = importlib.import_module(mod)
        cls = [c for c in vars(m).values() if isinstance(c,type) and issubclass(c,Star) and c is not Star and c.__module__==m.__name__]
        ok.append((n, bool(cls), [c.__name__ for c in cls]))
    except Exception as e:
        bad.append((n, type(e).__name__, str(e)[:160]))
print('OK', len(ok))
for x in ok: print(' ', x)
print('BAD', len(bad))
for x in bad: print(' ', x)
