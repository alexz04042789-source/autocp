# app.py
import os
from io import BytesIO
from typing import Optional

from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import JSONResponse, Response
from dotenv import load_dotenv
from PIL import Image

from ai_processor import AIProcessor

load_dotenv()

API_AUTH_TOKEN = os.getenv("API_AUTH_TOKEN", "").strip()

app = FastAPI(title="b24_ai_service")


def check_token(x_api_token: Optional[str], token_qs: Optional[str]) -> None:
    expected = API_AUTH_TOKEN
    provided = (x_api_token or token_qs or "").strip()

    if not expected:
        raise HTTPException(status_code=500, detail="API_AUTH_TOKEN is not set on server")

    if provided != expected:
        raise HTTPException(status_code=401, detail="Unauthorized")


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/process-image")
async def process_image(
    file: UploadFile = File(...),
    industry: Optional[str] = Form(None),
    manager_prompt: Optional[str] = Form(None),
    return_json: Optional[bool] = Form(False),
    x_api_token: Optional[str] = Header(None),
    token: Optional[str] = None,
):
    check_token(x_api_token, token)

    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="Uploaded file must be an image")

    try:
        original_bytes = await file.read()
        if not original_bytes:
            raise HTTPException(status_code=400, detail="Empty file")

        processor = AIProcessor()
        result = processor.process_image(
            original_bytes=original_bytes,
            industry=industry,
            manager_prompt=manager_prompt,
        )

        # Нормализуем на всякий случай
        img = Image.open(BytesIO(result.bytes_png)).convert("RGBA")
        out = BytesIO()
        img.save(out, format="PNG")
        png_bytes = out.getvalue()

        headers = {
            "X-AI-Remove-Overlays": str(result.used_step_remove_overlays).lower(),
            "X-AI-Background": str(result.used_step_background).lower(),
            "X-AI-BG-Description": result.bg_description_en or "",
        }

        if return_json:
            return JSONResponse(
                {
                    "status": "ok",
                    "used_step_remove_overlays": result.used_step_remove_overlays,
                    "used_step_background": result.used_step_background,
                    "bg_description_en": result.bg_description_en,
                    "size_bytes": len(png_bytes),
                },
                headers=headers,
            )

        return Response(content=png_bytes, media_type="image/png", headers=headers)

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))