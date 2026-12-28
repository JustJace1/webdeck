"""Double-click this on Windows."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from linuxdrive.app import main                      # noqa: E402

main()
