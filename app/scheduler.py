import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from . import database, crypto, emailer, demo_data
from .collector import collect_and_parse, CollectionError

logger = logging.getLogger("juniper_ops.scheduler")

scheduler = BackgroundScheduler()


def collect_one(switch_id: int, send_alert_if_issues: bool = True) -> dict:
    """Collects data for one switch, saves it, and optionally fires an alert email.
    Returns a result dict used by collect_all() to build the daily digest."""
    switch = database.get_switch(switch_id)
    if not switch:
        return {"switch": None, "status": "missing", "issues": [], "error_message": "Switch not found"}

    if switch.get("is_demo"):
        summary, metrics, issues, raw = demo_data.generate_live_point(switch_id)
        database.save_collection(switch_id, "success", summary, raw, issues)
        database.save_metrics(switch_id, metrics)
        settings = database.get_email_settings()
        if send_alert_if_issues and issues and settings and settings.get("send_alerts"):
            emailer.send_alert_email(switch["name"], issues)
        return {"switch": switch["name"], "status": "success", "issues": issues, "error_message": None}

    creds = dict(switch)
    creds["password"] = crypto.decrypt(switch["password_enc"])

    try:
        summary, metrics, issues, raw = collect_and_parse(creds)
        database.save_collection(switch_id, "success", summary, raw, issues)
        database.save_metrics(switch_id, metrics)
        logger.info("Collected data for switch %s (%s)", switch["name"], switch["host"])

        settings = database.get_email_settings()
        if send_alert_if_issues and issues and settings and settings.get("send_alerts"):
            emailer.send_alert_email(switch["name"], issues)

        return {"switch": switch["name"], "status": "success", "issues": issues, "error_message": None}
    except CollectionError as e:
        database.save_collection(switch_id, "error", {}, {}, [], error_message=str(e))
        logger.error("Collection failed for switch %s: %s", switch["name"], e)
        return {"switch": switch["name"], "status": "error", "issues": [], "error_message": str(e)}
    except Exception as e:
        database.save_collection(switch_id, "error", {}, {}, [], error_message=f"Unexpected error: {e}")
        logger.exception("Unexpected error collecting switch %s", switch["name"])
        return {"switch": switch["name"], "status": "error", "issues": [], "error_message": f"Unexpected error: {e}"}


def collect_all():
    results = [collect_one(sw["id"]) for sw in database.get_switches()]
    settings = database.get_email_settings()
    if results and settings and settings.get("send_daily_summary"):
        emailer.send_daily_summary_email(results)
    return results


def start(daily_hour: int = 9, daily_minute: int = 0):
    scheduler.add_job(
        collect_all,
        CronTrigger(hour=daily_hour, minute=daily_minute),
        id="daily_collection",
        replace_existing=True,
    )
    scheduler.start()
    logger.info("Scheduler started: daily collection at %02d:%02d", daily_hour, daily_minute)


def shutdown():
    scheduler.shutdown(wait=False)
