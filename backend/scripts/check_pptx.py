"""诊断：检查 python-pptx 是否可用。

用 `find_spec` 而不是 `import`：只探测模块存在性，不执行模块初始化
（`import pptx` 会连带加载 lxml 等依赖，几百毫秒）。ruff 也指出
`from pptx import Presentation` 在此处是未使用导入。
"""
import importlib.util

spec = importlib.util.find_spec("pptx")
if spec is None:
    print("python-pptx not installed")
else:
    print(f"python-pptx is installed: {spec.origin}")
