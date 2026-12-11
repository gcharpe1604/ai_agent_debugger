from pathlib import Path

import uvicorn
from dotenv import load_dotenv

from .app import create_app

if __name__ == "__main__":
    # examples/support_chat/.env; a variable already set in the shell wins.
    load_dotenv(Path(__file__).resolve().parents[2] / ".env", override=False, encoding="utf-8")
    uvicorn.run(create_app(), host="127.0.0.1", port=8100)
