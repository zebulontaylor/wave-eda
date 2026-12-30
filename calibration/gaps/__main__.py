"""Print the voltage holdouts and the necessary width at preset changes."""

import json

from . import report


if __name__ == "__main__":
    print(json.dumps(report(), indent=2))
