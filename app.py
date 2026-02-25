import os
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from dotenv import load_dotenv
from main import log, run_parser_workflow

load_dotenv()

API_AUTH_TOKEN = os.getenv("API_AUTH_TOKEN")

app = FastAPI()

# Используем .api_route, чтобы разрешить и GET, и POST
@app.api_route("/run/{deal_id_raw}", methods=["GET", "POST"])
async def run_deal(
    deal_id_raw: str,
    background_tasks: BackgroundTasks,
    request: Request,
    token: str = Query(...),
):
    log(f"Received {request.method} request for deal raw: {deal_id_raw}")

    # Убираем всё, кроме цифр (превращаем 'D_50114' в '50114')
    deal_id_str = "".join(filter(str.isdigit, deal_id_raw))
    
    if not deal_id_str:
        raise HTTPException(status_code=400, detail="Invalid deal ID format")
    
    deal_id = int(deal_id_str)

    # Проверка токена
    if token != API_AUTH_TOKEN:
        log(f"Access denied for token: {token}")
        raise HTTPException(status_code=401, detail="Unauthorized")

    # Запуск парсера в фоновом режиме
    background_tasks.add_task(run_parser_workflow, deal_id)
    return {"status": "started", "deal_id": deal_id, "method": request.method}