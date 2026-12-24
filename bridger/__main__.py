"""Allow invoking Bridger via `python -m bridger`."""
from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())