import sys

from pathlib import Path
from typing import List
import subprocess
import os
from fastapi import FastAPI, Request, UploadFile, File, Form
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse

from app.pdf_utils import chunk_pdf_sentences
import time

from datetime import datetime

from opencc import OpenCC
cc = OpenCC("s2twp")  # 簡體 → 正體（臺灣慣用字）


app = FastAPI()

templates = Jinja2Templates(directory="templates")
app.mount("/static", StaticFiles(directory="static"), name="static")

RAGTEST_DIR = Path("ragtest")
GRAPH_RAG_INPUT_DIR = RAGTEST_DIR / "input"
GRAPH_RAG_INPUT_DIR.mkdir(parents=True, exist_ok=True)

def get_knowledge_files():
    """列出原始輸入資料夾中的文件（PDF / TXT / DOCX）。"""
    files = []
    if not PROJECT_INPUT_DIR.exists():
        return files

    for p in PROJECT_INPUT_DIR.rglob("*"):
        if not p.is_file():
            continue
        if p.suffix.lower() not in {".pdf", ".txt", ".docx"}:
            continue

        stat = p.stat()
        files.append(
            {
                "name": p.name,
                "rel_path": str(p.relative_to(PROJECT_INPUT_DIR)),
                "size_kb": round(stat.st_size / 1024, 1),
                "mtime": datetime.fromtimestamp(stat.st_mtime),
            }
        )

    files.sort(key=lambda x: x["mtime"], reverse=True)
    return files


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

PROJECT_INPUT_DIR = Path("projects") / "default" / "input"
PROJECT_INPUT_DIR.mkdir(parents=True, exist_ok=True)


@app.get("/graphrag")
async def graphrag_home(request: Request):
    knowledge_files = get_knowledge_files()
    has_knowledge = len(knowledge_files) > 0

    return templates.TemplateResponse(
        "graphrag.html",
        {"request": request, "title": "GraphRAG Web",
          "knowledge_files": get_knowledge_files(),
          "has_knowledge": has_knowledge,
          "history": qa_history,  # 如果你想一進頁面就帶聊天紀錄，也可以順便加
        },
    )


@app.post("/graphrag/upload")
async def graphrag_upload(request: Request, upload: UploadFile = File(...)):
    """上傳新文件，切分內容並重新建立 / 更新整體知識圖譜。"""
    filename = upload.filename
    content = await upload.read()

    # 1. 儲存原始檔到 projects/default/input
    dest = PROJECT_INPUT_DIR / filename
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("wb") as f:
        f.write(content)

    # 2. 依副檔名做 chunk，丟到 ragtest/input
    suffix = dest.suffix.lower()
    if suffix == ".pdf":
        # 你自己的 PDF → sentence chunk 函式
        chunk_pdf_sentences(dest, GRAPH_RAG_INPUT_DIR)
    elif suffix == ".txt":
        # 簡單處理：直接複製一份 txt 當作一個 text_unit
        txt_dest = GRAPH_RAG_INPUT_DIR / dest.name
        with dest.open("r", encoding="utf-8", errors="ignore") as src, \
                txt_dest.open("w", encoding="utf-8") as tgt:
            tgt.write(src.read())
    # 其他格式（docx 等）可以視需求再補

    # 3. 跑 graphrag index：重建 / 更新知識圖譜
    cmd = [
        sys.executable,
        "-m",
        "graphrag",
        "index",
        "--config",
        "settings.yaml",
        "--root",
        ".",
    ]

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"

    start = time.perf_counter()
    try:
        result = subprocess.run(
            cmd,
            cwd=str(RAGTEST_DIR),
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=600,
        )
        elapsed = time.perf_counter() - start

        if result.returncode == 0:
            msg = f"✅ 已上傳並更新知識圖譜：{filename}（約 {elapsed:.1f} 秒）"
        else:
            msg = (
                f"⚠️ 已上傳檔案 {filename}，但更新知識圖譜時發生錯誤：\n"
                + (result.stderr or result.stdout or "")
            )

    except subprocess.TimeoutExpired:
        msg = f"⏰ 已上傳檔案 {filename}，但更新知識圖譜超過 600 秒仍未完成。"

    # 4. 更新左側文件清單
    knowledge_files = get_knowledge_files()
    has_knowledge = len(knowledge_files) > 0

    return templates.TemplateResponse(
        "graphrag.html",
        {
            "request": request,
            "title": "合約知識圖譜平台",
            "message": msg,
            "knowledge_files": knowledge_files,
            "has_knowledge": has_knowledge,
            "history": qa_history,
        },
    )


@app.post("/graphrag/build")
async def graphrag_build(request: Request):
    """
    相當於在 ragtest 資料夾中執行：
    python -m graphrag index --root .
    """
    cmd = [
        sys.executable,
        "-m",
        "graphrag",
        "index",
        "--config",
        "settings.yaml",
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
            "knowledge_files": get_knowledge_files(),
            "history": qa_history,
        },
    )


@app.post("/graphrag/ask")
async def graphrag_ask(
    request: Request,
    question: str = Form(...),
    mode: str = Form("local"),
):
    # 1. 基本檢查
    question = question.strip()
    if not question:
        knowledge_files = get_knowledge_files()
        has_knowledge = len(knowledge_files) > 0

        return templates.TemplateResponse(
            "graphrag.html",
            {
                "request": request,
                "title": "合約知識圖譜平台",
                "answer": "⚠️ 問題不可為空。",
                "history": qa_history,
                "knowledge_files": get_knowledge_files(),
                "has_knowledge": has_knowledge,
            },
        )

    # 2. 查詢模式（先支援 local / global）
    if mode not in ("local", "global"):
        mode = "local"

    # 3. 給 GraphRAG 的實際 query：附上繁體說明
    full_query = (
    question
    + "。請務必使用**台灣工程合約常用正式用語**作答，避免使用中國大陸或其他地區的詞彙。"
    + "回覆內容需完全使用繁體中文，並遵循以下規範："
    + "\n1. 用語範例（請務必採用）：業主、承包商、分包商、工期展延、契約文件、驗收、缺失改善、違約金、停工、開工前會議、施工日誌。"
    + "\n2. 請避免使用（不得出現）：甲方、乙方、顺延、施工单位、劳务工人、法律法规、条例、合同、整改。"
    + "\n3. 若需引用條文，請使用「第X條第Y項」之台灣慣用格式。"
    + "\n4. 回答內容請保持專業法律助理語氣，並提供明確可操作之建議。"
    + "\n5. 所有術語必須符合台灣公共工程與民法、政府採購法、職安法等相關法律語境。"
    + "\n6. 若內容中不慎出現中國大陸用語，請自動轉換為台灣工程常用詞彙。"
    )



    cmd = [
        sys.executable,        # 用目前這個 venv 的 python
        "-m",
        "graphrag",
        "query",
        "--config",
        "settings.yaml",
        "--root",
        ".",
        "--method",
        mode,                  # "local" 或 "global"
        "--query",
        full_query,
    ]

    # 4. 子行程環境：強制 Python 用 UTF-8 輸出
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"

    print(">>> [ASK CMD]", cmd)
    start = time.perf_counter()

    try:
        result = subprocess.run(
            cmd,
            cwd=str(RAGTEST_DIR),   # 在 ragtest 目錄裡執行
            env=env,
            text=True,
            encoding="utf-8",       # ✅ 父程序也用 UTF-8 讀取輸出
            errors="replace",       # ✅ 避免遇到怪字就整個爆掉
            capture_output=True,
            timeout=360,
        )
        elapsed = time.perf_counter() - start

        stdout_text = result.stdout or ""
        stderr_text = result.stderr or ""

        stdout_preview = stdout_text[:300] if stdout_text else "(no stdout)"
        stderr_preview = stderr_text[:300] if stderr_text else "(no stderr)"
        print(">>> [ASK RETURN]", result.returncode)
        print(">>> [ASK STDOUT]", stdout_preview)
        print(">>> [ASK STDERR]", stderr_preview)

        # 5. 只要有 stdout，就視為主要回答；stderr 當作附加日誌
        if stdout_text.strip():
            raw_answer = stdout_text
            raw_logs = stderr_text.strip()
        else:
            # 完全沒有 stdout，才當成錯誤，把 stderr 全部秀出來
            error_text = stderr_text or "（沒有輸出內容）"
            raw_answer = "❌ 查詢失敗（GraphRAG 未回傳答案）"
            raw_logs = error_text

    except subprocess.TimeoutExpired:
        elapsed = time.perf_counter() - start
        raw_answer = "⏰ 查詢超過 360 秒仍未完成，已中止。請檢查模型或網路狀況。"
        raw_logs = ""

    # 6. 統一簡轉繁（臺灣用字）
    main_answer = cc.convert(raw_answer)
    log_text = cc.convert(raw_logs) if raw_logs else ""

    # 7. 紀錄聊天歷史（最多 10 筆）
    qa_history.append(
        {
            "question": question,   # 使用者原始問題
            "mode": mode,
            "answer": main_answer,
            "logs": log_text,
            "elapsed": elapsed,
        }
    )
    if len(qa_history) > 10:
        qa_history.pop(0)

    knowledge_files = get_knowledge_files()
    has_knowledge = len(knowledge_files) > 0

    # 8. 回傳模板
    return templates.TemplateResponse(
        "graphrag.html",
        {
            "request": request,
            "title": "合約知識圖譜平台",
            "answer": main_answer,
            "question": question,
            "mode": mode,
            "elapsed": elapsed,
            "history": qa_history,
            "knowledge_files": get_knowledge_files(),
            "has_knowledge": has_knowledge,
        },
    )
