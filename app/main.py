import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Form, Request, BackgroundTasks, HTTPException
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import database, crypto, scheduler, emailer, demo_data

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

BASE_DIR = __file__.rsplit("/", 1)[0]
templates = Jinja2Templates(directory=f"{BASE_DIR}/templates")


@asynccontextmanager
async def lifespan(app: FastAPI):
    database.init_db()
    scheduler.start()
    yield
    scheduler.shutdown()


app = FastAPI(title="Juniper Ops Dashboard", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=f"{BASE_DIR}/static"), name="static")


@app.get("/")
def root():
    return RedirectResponse(url="/switches")


@app.get("/switches")
def list_switches(request: Request):
    switches = database.get_switches()
    enriched = []
    for sw in switches:
        latest = database.get_latest_collection(sw["id"])
        issues = json.loads(latest["issues_json"]) if latest and latest.get("issues_json") else []
        enriched.append({**sw, "latest": latest, "issue_count": len(issues)})
    email_ok = emailer.is_configured()
    return templates.TemplateResponse(
        "index.html",
        {"request": request, "switches": enriched, "email_configured": email_ok, "active": "switches"},
    )


@app.post("/switches")
def add_switch(
    background_tasks: BackgroundTasks,
    name: str = Form(...),
    host: str = Form(...),
    port: int = Form(22),
    username: str = Form(...),
    password: str = Form(...),
):
    if database.get_switch_by_name(name):
        raise HTTPException(status_code=400, detail="A switch with this name already exists")
    password_enc = crypto.encrypt(password)
    switch_id = database.add_switch(name, host, port, username, password_enc)
    background_tasks.add_task(scheduler.collect_one, switch_id)
    return RedirectResponse(url="/switches", status_code=303)


@app.post("/switches/demo")
def add_demo_switch():
    switch_id = demo_data.seed_demo_switch()
    return RedirectResponse(url=f"/switches/{switch_id}", status_code=303)


@app.post("/switches/{switch_id}/delete")
def remove_switch(switch_id: int):
    database.delete_switch(switch_id)
    return RedirectResponse(url="/switches", status_code=303)


@app.post("/switches/{switch_id}/collect")
def trigger_collect(switch_id: int, background_tasks: BackgroundTasks):
    if not database.get_switch(switch_id):
        raise HTTPException(status_code=404, detail="Switch not found")
    background_tasks.add_task(scheduler.collect_one, switch_id)
    return {"status": "collection started"}


@app.get("/switches/{switch_id}")
def switch_dashboard(request: Request, switch_id: int):
    switch = database.get_switch(switch_id)
    if not switch:
        raise HTTPException(status_code=404, detail="Switch not found")
    return templates.TemplateResponse(
        "dashboard.html", {"request": request, "switch": switch, "active": "switches"}
    )


# ---- email settings page ------------------------------------------------

@app.get("/settings/email")
def email_settings_page(request: Request):
    settings = database.get_email_settings() or {}
    return templates.TemplateResponse(
        "email_setup.html",
        {
            "request": request,
            "settings": settings,
            "configured": emailer.is_configured(),
            "active": "email",
        },
    )


@app.post("/settings/email")
def save_email_settings(
    smtp_host: str = Form(...),
    smtp_port: int = Form(587),
    security: str = Form("starttls"),
    smtp_username: str = Form(""),
    smtp_password: str = Form(""),
    from_address: str = Form(...),
    to_addresses: str = Form(...),
    send_daily_summary: bool = Form(False),
    send_alerts: bool = Form(False),
):
    existing = database.get_email_settings()
    password_enc = existing.get("smtp_password_enc") if existing else None
    if smtp_password:
        password_enc = crypto.encrypt(smtp_password)

    database.save_email_settings(
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        security=security,
        smtp_username=smtp_username,
        smtp_password_enc=password_enc,
        from_address=from_address,
        to_addresses=to_addresses,
        send_daily_summary=1 if send_daily_summary else 0,
        send_alerts=1 if send_alerts else 0,
    )
    return RedirectResponse(url="/settings/email", status_code=303)


@app.post("/settings/email/test")
def test_email_settings():
    ok, message = emailer.send_test_email()
    return {"ok": ok, "message": message}


# ---- JSON API for the dashboard -----------------------------------------

@app.get("/api/switches/{switch_id}/summary")
def api_summary(switch_id: int):
    switch = database.get_switch(switch_id)
    if not switch:
        raise HTTPException(status_code=404, detail="Switch not found")
    latest = database.get_latest_collection(switch_id)
    if not latest:
        return {"switch": switch["name"], "status": "no_data"}
    return {
        "switch": switch["name"],
        "status": latest["status"],
        "error_message": latest["error_message"],
        "collected_at": latest["collected_at"],
        "summary": json.loads(latest["summary_json"]) if latest["summary_json"] else {},
        "raw": json.loads(latest["raw_json"]) if latest["raw_json"] else {},
        "issues": json.loads(latest["issues_json"]) if latest["issues_json"] else [],
    }


@app.get("/api/switches/{switch_id}/history")
def api_history(switch_id: int, metric: str, limit: int = 200):
    if not database.get_switch(switch_id):
        raise HTTPException(status_code=404, detail="Switch not found")
    return database.get_metric_history(switch_id, metric, limit)


@app.get("/api/switches/{switch_id}/collections")
def api_collections(switch_id: int, limit: int = 30):
    if not database.get_switch(switch_id):
        raise HTTPException(status_code=404, detail="Switch not found")
    return database.get_collection_history(switch_id, limit)
