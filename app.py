# app.py
import os
import b24
from formatter import process_kp_logic

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from dotenv import load_dotenv
from main import log, run_parser_workflow

load_dotenv()

API_AUTH_TOKEN = os.getenv("API_AUTH_TOKEN")
B24_WEBHOOK_URL = os.getenv("B24_WEBHOOK_URL", "").strip()
KP_RESULT_FIELD_CODE = os.getenv("KP_RESULT_FIELD_CODE", "UF_CRM_1772352164152").strip()
FORMAT_KP_TEMPLATE_ID = os.getenv("FORMAT_KP_TEMPLATE_ID", "").strip()

app = FastAPI()


@app.api_route("/run/{deal_id_raw}", methods=["GET", "POST"])
async def run_deal(
    deal_id_raw: str,
    background_tasks: BackgroundTasks,
    request: Request,
    token: str = Query(...),
):
    log(f"Received {request.method} request for deal raw: {deal_id_raw}")

    deal_id_str = "".join(filter(str.isdigit, deal_id_raw))
    if not deal_id_str:
        raise HTTPException(status_code=400, detail="Invalid deal ID format")
    deal_id = int(deal_id_str)

    if token != API_AUTH_TOKEN:
        log(f"Access denied for token: {token}")
        raise HTTPException(status_code=401, detail="Unauthorized")

    background_tasks.add_task(run_parser_workflow, deal_id)
    return {"status": "started", "deal_id": deal_id, "method": request.method}


def _parse_template_id(value: str) -> int:
    value = (value or "").strip()
    if not value:
        raise HTTPException(status_code=500, detail="FORMAT_KP_TEMPLATE_ID is not set on server")
    try:
        return int(value)
    except ValueError:
        raise HTTPException(status_code=500, detail=f"FORMAT_KP_TEMPLATE_ID is invalid: {value}")


@app.api_route("/format_kp/{deal_id_raw}", methods=["GET", "POST"])
async def format_kp(
    deal_id_raw: str,
    request: Request,
    token: str = Query(...),
    filename: str | None = Query(None),
):
    log(f"Received {request.method} request for format_kp raw: {deal_id_raw}")

    deal_id_str = "".join(filter(str.isdigit, deal_id_raw))
    if not deal_id_str:
        raise HTTPException(status_code=400, detail="Invalid deal ID format")
    deal_id = int(deal_id_str)

    if token != API_AUTH_TOKEN:
        log(f"Access denied for token: {token}")
        raise HTTPException(status_code=401, detail="Unauthorized")

    if not B24_WEBHOOK_URL:
        raise HTTPException(status_code=500, detail="B24_WEBHOOK_URL is not set on server")

    template_id = _parse_template_id(FORMAT_KP_TEMPLATE_ID)

    if not filename:
        filename = f"KP_formatted_ID{deal_id}.docx"

    try:
        log(f"format_kp: creating document for deal {deal_id} by templateId={template_id}")
        src_bytes = b24.create_and_get_document_content(
            B24_WEBHOOK_URL,
            template_id=template_id,
            deal_id=deal_id,
        )
        log(f"format_kp: downloaded {len(src_bytes)} bytes for deal {deal_id}")

        out_bytes = process_kp_logic(src_bytes)
        log(f"format_kp: formatted {len(out_bytes)} bytes for deal {deal_id}")

        ok = b24.upload_kp_to_deal(
            B24_WEBHOOK_URL,
            deal_id,
            out_bytes,
            filename,
            KP_RESULT_FIELD_CODE,
        )
        log(f"format_kp: upload result={ok} for deal {deal_id}")

    except Exception as e:
        log(f"format_kp failed for deal {deal_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

    return {
        "status": "ok",
        "deal_id": deal_id,
        "uploaded": bool(ok),
        "field_code": KP_RESULT_FIELD_CODE,
        "filename": filename,
        "template_id": template_id,
    }