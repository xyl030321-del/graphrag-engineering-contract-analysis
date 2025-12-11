import os
import sys
import time
from pathlib import Path
from typing import List, Tuple

from fastapi import (
    FastAPI,
    Request,
    UploadFile,
    File,
    Form,
    Depends,
)
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from sqlalchemy.orm import Session

from datetime import datetime

from app.pdf_utils import chunk_pdf_sentences
from app.db import SessionLocal, Base, engine
from app.db_models import Project, QAHistory

from opencc import OpenCC

cc = OpenCC("s2twp")

# ---------------- 路徑與基本設定 ----------------

BASE_DIR = Path(__file__).resolve().parents[1]

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
app = FastAPI()

# static -> static/css/style.css
STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# DB 初始化
Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# GraphRAG 共用資料夾
RAGTEST_BASE_DIR = BASE_DIR / "ragtest"
RAGTEST_BASE_DIR.mkdir(parents=True, exist_ok=True)

# 如果你的 settings.yaml 放在別的地方，這裡改一下路徑
SETTINGS_PATH = BASE_DIR / "settings.yaml"

# 原始工程案檔案根目錄
PROJECTS_BASE_DIR = BASE_DIR / "projects"
PROJECTS_BASE_DIR.mkdir(parents=True, exist_ok=True)


def get_project_paths(project_id: int) -> Tuple[Path, Path, Path]:
    """
    回傳:
    - proj_input_dir: projects/{id}/input
    - rag_root_dir:   ragtest/project_{id}
    - rag_input_dir:  ragtest/project_{id}/input
    """
    proj_root = PROJECTS_BASE_DIR / str(project_id)
    proj_input_dir = proj_root / "input"
    proj_input_dir.mkdir(parents=True, exist_ok=True)

    rag_root_dir = RAGTEST_BASE_DIR / f"project_{project_id}"
    rag_root_dir.mkdir(parents=True, exist_ok=True)

    rag_input_dir = rag_root_dir / "input"
    rag_input_dir.mkdir(parents=True, exist_ok=True)

    return proj_input_dir, rag_root_dir, rag_input_dir


def get_knowledge_files(project_id: int) -> List[dict]:
    """
    列出 projects/{id}/input 下面的 PDF / TXT 檔案
    """
    proj_input_dir, _, _ = get_project_paths(project_id)
    files: List[dict] = []
    if not proj_input_dir.exists():
        return files

    for p in proj_input_dir.rglob("*"):
        if not p.is_file():
            continue
        if p.suffix.lower() not in {".pdf", ".txt"}:
            continue

        stat = p.stat()
        files.append(
            {
                "name": p.name,
                "rel_path": str(p.relative_to(proj_input_dir)),
                "size_kb": round(stat.st_size / 1024, 1),
                "mtime": datetime.fromtimestamp(stat.st_mtime),
            }
        )

    files.sort(key=lambda x: x["mtime"], reverse=True)
    return files


# ---------------- 頁面路由：工程案列表 ----------------

@app.get("/", response_class=HTMLResponse)
async def root():
    return RedirectResponse(url="/projects")


@app.get("/projects", response_class=HTMLResponse)
async def list_projects(request: Request, db: Session = Depends(get_db)):
    projects = db.query(Project).order_by(Project.id).all()
    return templates.TemplateResponse(
        "projects.html",
        {
            "request": request,
            "projects": projects,
        },
    )


@app.post("/projects/create", response_class=HTMLResponse)
async def create_project(
    request: Request,
    name: str = Form(...),
    description: str | None = Form(None),
    db: Session = Depends(get_db),
):
    project = Project(name=name, description=description)
    db.add(project)
    db.commit()
    db.refresh(project)

    # 建立對應資料夾
    get_project_paths(project.id)

    return HTMLResponse(
        f"<script>alert('已建立工程案 {project.name}');"
        f"window.location.href='/projects';</script>"
    )


# ---------------- GraphRAG：工程案首頁 ----------------

@app.get("/projects/{project_id}/graphrag", response_class=HTMLResponse)
async def graphrag_project_home(
    project_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return HTMLResponse("工程案不存在", status_code=404)

    knowledge_files = get_knowledge_files(project_id)
    history = (
        db.query(QAHistory)
        .filter(QAHistory.project_id == project_id)
        .order_by(QAHistory.created_at.desc())
        .limit(10)
        .all()
    )

    return templates.TemplateResponse(
        "graphrag.html",
        {
            "request": request,
            "title": f"{project.name}｜合約知識圖譜平台",
            "project_id": project_id,
            "project_name": project.name,
            "knowledge_files": knowledge_files,
            "has_knowledge": len(knowledge_files) > 0,
            "history": history,
            "question": "",
            "mode": "local",
        },
    )


# ---------------- GraphRAG：上傳 & 建圖 ----------------

@app.post("/projects/{project_id}/graphrag/upload", response_class=HTMLResponse)
async def graphrag_project_upload(
    project_id: int,
    request: Request,
    upload: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return HTMLResponse("工程案不存在", status_code=404)

    proj_input_dir, rag_root_dir, rag_input_dir = get_project_paths(project_id)

    filename = upload.filename
    content = await upload.read()

    # 1. 存到 projects/{id}/input
    dest = proj_input_dir / filename
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("wb") as f:
        f.write(content)

    # 2. 放到 rag_input_dir
    suffix = dest.suffix.lower()
    if suffix == ".pdf":
        chunk_pdf_sentences(dest, rag_input_dir)
    elif suffix == ".txt":
        txt_dest = rag_input_dir / dest.name
        with dest.open("r", encoding="utf-8", errors="ignore") as src, txt_dest.open(
            "w", encoding="utf-8"
        ) as tgt:
            tgt.write(src.read())

    # 3. 跑 graphrag index
    cmd = [
        sys.executable,
        "-m",
        "graphrag",
        "index",
        "--config",
        str(SETTINGS_PATH),
        "--root",
        ".",
    ]

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"

    start = time.perf_counter()
    try:
        result = subprocess.run(
            cmd,
            cwd=str(rag_root_dir),
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=600,
        )
        elapsed = time.perf_counter() - start

        if result.returncode == 0:
            msg = f"✅ 已上傳並更新工程案「{project.name}」的知識圖譜：{filename}（約 {elapsed:.1f} 秒）"
        else:
            msg = (
                f"⚠️ 已上傳檔案 {filename}，但更新知識圖譜時發生錯誤：\n"
                + (result.stderr or result.stdout or "")
            )
    except subprocess.TimeoutExpired:
        msg = f"⏰ 已上傳檔案 {filename}，但更新知識圖譜超過 600 秒仍未完成。"

    knowledge_files = get_knowledge_files(project_id)
    history = (
        db.query(QAHistory)
        .filter(QAHistory.project_id == project_id)
        .order_by(QAHistory.created_at.desc())
        .limit(10)
        .all()
    )

    return templates.TemplateResponse(
        "graphrag.html",
        {
            "request": request,
            "title": f"{project.name}｜合約知識圖譜平台",
            "project_id": project_id,
            "project_name": project.name,
            "message": msg,
            "knowledge_files": knowledge_files,
            "has_knowledge": len(knowledge_files) > 0,
            "history": history,
            "question": "",
            "mode": "local",
        },
    )


# ---------------- GraphRAG：問答 ----------------

@app.post("/projects/{project_id}/graphrag/ask", response_class=HTMLResponse)
async def graphrag_project_ask(
    project_id: int,
    request: Request,
    question: str = Form(...),
    mode: str = Form("local"),
    db: Session = Depends(get_db),
):
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return HTMLResponse("工程案不存在", status_code=404)

    _, rag_root_dir, _ = get_project_paths(project_id)

    question = question.strip()
    if not question:
        knowledge_files = get_knowledge_files(project_id)
        history = (
            db.query(QAHistory)
            .filter(QAHistory.project_id == project_id)
            .order_by(QAHistory.created_at.desc())
            .limit(10)
            .all()
        )
        return templates.TemplateResponse(
            "graphrag.html",
            {
                "request": request,
                "title": f"{project.name}｜合約知識圖譜平台",
                "project_id": project_id,
                "project_name": project.name,
                "answer": "⚠️ 問題不可為空。",
                "knowledge_files": knowledge_files,
                "has_knowledge": len(knowledge_files) > 0,
                "history": history,
                "question": "",
                "mode": mode,
            },
        )

    if mode not in ("local", "global"):
        mode = "local"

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
        sys.executable,
        "-m",
        "graphrag",
        "query",
        "--config",
        str(SETTINGS_PATH),
        "--root",
        ".",
        "--method",
        mode,
        "--query",
        full_query,
    ]

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"

    print(">>> [ASK CMD]", cmd)
    start = time.perf_counter()

    try:
        result = subprocess.run(
            cmd,
            cwd=str(rag_root_dir),
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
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

        if stdout_text.strip():
            raw_answer = stdout_text
            raw_logs = stderr_text.strip()
        else:
            error_text = stderr_text or "（沒有輸出內容）"
            raw_answer = "❌ 查詢失敗（GraphRAG 未回傳答案）"
            raw_logs = error_text
    except subprocess.TimeoutExpired:
        elapsed = time.perf_counter() - start
        raw_answer = "⏰ 查詢超過 360 秒仍未完成，已中止。請檢查模型或網路狀況。"
        raw_logs = ""

    main_answer = cc.convert(raw_answer)
    log_text = cc.convert(raw_logs) if raw_logs else ""

    qa_row = QAHistory(
        project_id=project_id,
        question=question,
        answer=main_answer,
        mode=mode,
        elapsed=int(elapsed) if elapsed is not None else None,
        logs=log_text,
    )
    db.add(qa_row)
    db.commit()

    history = (
        db.query(QAHistory)
        .filter(QAHistory.project_id == project_id)
        .order_by(QAHistory.created_at.desc())
        .limit(10)
        .all()
    )
    knowledge_files = get_knowledge_files(project_id)

    return templates.TemplateResponse(
        "graphrag.html",
        {
            "request": request,
            "title": f"{project.name}｜合約知識圖譜平台",
            "project_id": project_id,
            "project_name": project.name,
            "answer": main_answer,
            "question": question,
            "mode": mode,
            "elapsed": elapsed,
            "history": history,
            "knowledge_files": knowledge_files,
            "has_knowledge": len(knowledge_files) > 0,
        },
    )
