"""python -m research_app：固定本地回环地址，不暴露到局域网。"""

import uvicorn

from research_app.main import app

uvicorn.run(app, host="127.0.0.1", port=8001)
