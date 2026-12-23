#!/usr/bin/env python3
"""用真实 AstrBot 4.29.4 核心做套件加载测试（不启动完整机器人）。"""
import asyncio, functools, importlib, json, os, shutil, sys, traceback
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent.parent
ROOT = Path('/tmp/her-suite-test')
if ROOT.exists():
    shutil.rmtree(ROOT)
(ROOT / 'data' / 'plugins').mkdir(parents=True)
shutil.copytree(HERE / 'suite' / 'astrbot_plugin_her_suite', ROOT / 'data' / 'plugins' / 'astrbot_plugin_her_suite')
os.environ['ASTRBOT_ROOT'] = str(ROOT)
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
sys.path.insert(0, '/tmp/her-suite-deps')
if '/root/astrbot-venv/lib/python3.12/site-packages' not in sys.path:
    sys.path.insert(0, '/root/astrbot-venv/lib/python3.12/site-packages')

from astrbot.api import AstrBotConfig
from astrbot.api.star import Star
from astrbot.core.star.star import star_map, star_registry
from astrbot.core.star.star_handler import star_handlers_registry
from astrbot.core.provider.register import llm_tools

class AnyStub:
    def __init__(self, *a, **k): pass
    def __call__(self, *a, **k): return AnyStub()
    def __getattr__(self, name): return AnyStub()
    def __bool__(self): return True
    def __iter__(self): return iter(())
    def __getitem__(self, key): return AnyStub()

class DummyContext:
    def __init__(self):
        self.platform_manager = SimpleNamespace(platform_insts=[], platforms=[])
        self.registered_web_apis = []
        self.conversation_manager = AnyStub()
        self._config = {}
    def get_config(self, umo=None): return {}
    def get_using_provider(self, *a, **k): return None
    def get_using_provider_async(self, *a, **k): return None
    def get_provider_by_id(self, *a, **k): return None
    def get_using_tts_provider_async(self, *a, **k): return None
    def register_web_api(self, *a, **k): self.registered_web_apis.append((a, k))
    def add_llm_tools(self, *a, **k): pass
    def remove_llm_tools(self, *a, **k): pass
    def get_llm_tool_manager(self): return AnyStub()
    def llm_generate(self, *a, **k): return AnyStub()
    def tool_loop_agent(self, *a, **k): return AnyStub()
    def send_message(self, *a, **k): return AnyStub()
    def get_current_chat_provider_id(self, *a, **k): return ''
    def __getattr__(self, name):
        return AnyStub()

def main():
    suite_schema = json.loads((ROOT / 'data' / 'plugins' / 'astrbot_plugin_her_suite' / '_conf_schema.json').read_text(encoding='utf-8'))
    cfg = AstrBotConfig(config_path=str(ROOT / 'data' / 'config' / 'astrbot_plugin_her_suite_config.json'), schema=suite_schema)
    _disabled = [x for x in os.environ.get('DISABLED', '').split(',') if x]
    if _disabled:
        cfg['disabled_plugins'] = _disabled
    mod = importlib.import_module('data.plugins.astrbot_plugin_her_suite.main')
    cls = mod.HerSuitePlugin
    md = star_map.get(cls.__module__)
    if md:
        md.name = 'astrbot_plugin_her_suite'
    inst = cls(context=DummyContext(), config=cfg)
    print('\n=== SUITE LOADED ===')
    print(json.dumps(inst.status(), ensure_ascii=False, indent=1))
    print('subplugins loaded:', len(inst._subplugins), 'errors:', len(inst._load_errors))
    # 校验绑定
    bad_partials = []
    for h in star_handlers_registry:
        if '.vendored.' in (h.handler_module_path or ''):
            if not (isinstance(h.handler, functools.partial) and isinstance(h.handler.args[0], Star)):
                bad_partials.append((h.handler_name, h.handler_module_path, type(h.handler).__name__))
    print('unbound handlers:', len(bad_partials), bad_partials[:5])
    bound = sum(1 for h in star_handlers_registry if isinstance(h.handler, functools.partial) and '.vendored.' in (h.handler_module_path or ''))
    print('bound handlers:', bound)
    tools = [t for t in llm_tools.func_list if isinstance(getattr(t, 'handler', None), functools.partial)]
    print('bound llm tools:', len(tools))
    print('star_registry names:', [m.name for m in star_registry][:30])
    loaded_dirs = {r['dir'] for r in inst._subplugins}
    expected = {p.name for p in (ROOT / 'data' / 'plugins' / 'astrbot_plugin_her_suite' / 'vendored').iterdir() if p.is_dir()}
    print('not loaded:', sorted(expected - loaded_dirs))
    # 套件停用应让所有子插件 handler 一起失效（activated 代理）
    from astrbot.core.star.star_handler import EventType
    suite_md = star_map.get(cls.__module__)
    before = len(star_handlers_registry.get_handlers_by_event_type(EventType.AdapterMessageEvent))
    suite_md.activated = False
    after = len(star_handlers_registry.get_handlers_by_event_type(EventType.AdapterMessageEvent))
    suite_md.activated = True
    print('activated handlers:', before, '->', after, '(suite off)')
    ok_off = after < before
    # 模拟 AstrBot 卸载套件：清模块/注册、再装一次
    from astrbot.core.star.star_manager import PluginManager
    pm_stub = object.__new__(PluginManager)
    pm_stub._cleanup_plugin_state('astrbot_plugin_her_suite')
    mod2 = importlib.import_module('data.plugins.astrbot_plugin_her_suite.main')
    cls2 = mod2.HerSuitePlugin
    md2 = star_map.get(cls2.__module__)
    if md2: md2.name = 'astrbot_plugin_her_suite'
    inst2 = cls2(context=DummyContext(), config=cfg)
    print('reload loaded:', len(inst2._subplugins), 'errors:', len(inst2._load_errors))
    print('reload handlers bound:', sum(1 for h in star_handlers_registry if isinstance(h.handler, functools.partial) and '.vendored.' in (h.handler_module_path or '')))
    ok_reload = len(inst2._subplugins) == len(expected - {'__pycache__'}) - len(set(os.environ.get('DISABLED', '').split(',')) - {''}) and not inst2._load_errors
    return 0 if len(inst._load_errors) == 0 and not bad_partials and ok_off and ok_reload else 1

if __name__ == '__main__':
    sys.exit(main())
