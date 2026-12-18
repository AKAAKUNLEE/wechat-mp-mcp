"""允许 python -m wechat_mp_mcp 直接启动。"""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
