"""Bundle entry point.

Claude Desktop runs this file directly, so it cannot rely on the package
being installed or on relative imports resolving. Putting ``src`` on the
path first makes the same code work whether it was pip-installed or is
sitting unpacked inside an .mcpb bundle.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from clo_mcp.server import main  # noqa: E402

if __name__ == "__main__":
    main()
