"""让 app 包内的模块无论从哪个工作目录启动都能 import 到项目根下的采集器。"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
