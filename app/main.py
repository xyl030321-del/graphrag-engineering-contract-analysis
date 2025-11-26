from pathlib import Path
from typing import List
import subprocess

from fastapi import FastAPI, Request, UploadFile, File, Form
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse

from app.pdf_utils import chunk_pdf_sentences
import time

app = FastAPI()

templates = Jinja2Templates(directory="templates")
app.mount("/static", StaticFiles(directory="static"), name="static")

RAGTEST_DIR = Path("ragtest")
GRAPH_RAG_INPUT_DIR = RAGTEST_DIR / "input"
GRAPH_RAG_INPUT_DIR.mkdir(parents=True, exist_ok=True)

# 🔥 簡單的記憶體聊天紀錄（伺服器關掉就會消失）
qa_history: List[dict] = []

# 根目錄 → 自動導到 /graphrag（方便你只打 127.0.0.1:8000）
@app.get("/")
async def root():
    return RedirectResponse(url="/graphrag")


# 檔案路徑設定
UPLOAD_DIR = Path("projects/default/input")
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

RAGTEST_DIR = Path("ragtest")
GRAPH_RAG_INPUT_DIR = RAGTEST_DIR / "input"
GRAPH_RAG_INPUT_DIR.mkdir(parents=True, exist_ok=True)


@app.get("/graphrag")
async def graphrag_home(request: Request):
    return templates.TemplateResponse(
        "graphrag.html",
        {"request": request, "title": "GraphRAG Web"},
    )


@app.post("/graphrag/upload")
async def graphrag_upload(
    request: Request,
    files: List[UploadFile] = File(...),
):
    saved_files: List[str] = []

    for file in files:
        dest = UPLOAD_DIR / file.filename
        contents = await file.read()
        with dest.open("wb") as f:
            f.write(contents)
        saved_files.append(file.filename)

        suffix = dest.suffix.lower()
        if suffix == ".pdf":
            # PDF → 一句一個 txt，存在 ragtest/input
            chunk_pdf_sentences(dest, GRAPH_RAG_INPUT_DIR)
        elif suffix == ".txt":
            txt_target = GRAPH_RAG_INPUT_DIR / file.filename
            txt_target.write_text(dest.read_text(encoding="utf-8"), encoding="utf-8")

    message = f"已上傳 {len(saved_files)} 個檔案，PDF 已轉成多個 txt 檔案供 GraphRAG 使用。"

    return templates.TemplateResponse(
        "graphrag.html",
        {
            "request": request,
            "title": "GraphRAG Web",
            "message": message,
            "uploaded_files": saved_files,
        },
    )


@app.post("/graphrag/build")
async def graphrag_build(request: Request):
    """
    相當於在 ragtest 資料夾中執行：
    python -m graphrag index --root .
    """
    cmd = [
        "python",
        "-m",
        "graphrag",
        "index",
        "--root",
        ".",
    ]

    try:
        result = subprocess.run(
            cmd,
            cwd=str(RAGTEST_DIR),
            capture_output=True,
            text=True,
            check=True,
        )
        build_message = "知識圖譜建立完成 ✅"
    except subprocess.CalledProcessError as e:
        build_message = "知識圖譜建立失敗 ❌：\n" + (e.stderr or e.stdout or "")[:400]

    return templates.TemplateResponse(
        "graphrag.html",
        {
            "request": request,
            "title": "GraphRAG Web",
            "build_message": build_message,
        },
    )


@app.post("/graphrag/ask")
async def graphrag_ask(
    request: Request,
    question: str = Form(...),
    mode: str = Form("local"),
):
    question = question.strip()
    if not question:
        return templates.TemplateResponse(
            "graphrag.html",
            {
                "request": request,
                "title": "GraphRAG Web",
                "answer": "⚠️ 問題不可為空。",
            },
        )

    if mode not in ("local", "global"):
        mode = "local"

    cmd = [
        "python",
        "-m",
        "graphrag",
        "query",
        "--root",
        ".",
        "--method",
        mode,
        "--query",
        question,
    ]

    print(">>> [ASK] start query:", cmd)
    start = time.perf_counter()

    try:
        result = subprocess.run(
            cmd,
            cwd=str(RAGTEST_DIR),
            text=True,
            capture_output=True,
            timeout=360,
        )
        elapsed = time.perf_counter() - start
        print(">>> [ASK] query finished, returncode =", result.returncode)

        if result.returncode != 0:
            answer = "❌ 查詢失敗（非 0 回傳碼）：\n" + (result.stderr or result.stdout or "")[:400]
        else:
            answer = result.stdout or "(沒有輸出)"

    except subprocess.TimeoutExpired:
        elapsed = time.perf_counter() - start
        answer = "⏰ 查詢超過 90 秒仍未完成，已中止。請檢查模型或網路狀況。"

    # 📝 把這次問答存進聊天紀錄（最多保留 10 筆）
    qa_history.append(
        {
            "question": question,
            "mode": mode,
            "answer": answer,
            "elapsed": elapsed,
        }
    )
    if len(qa_history) > 10:
        qa_history.pop(0)

    return templates.TemplateResponse(
        "graphrag.html",
        {
            "request": request,
            "title": "GraphRAG Web",
            "answer": answer,
            "question": question,
            "mode": mode,
            "elapsed": elapsed,
            "history": qa_history,
        },
    )