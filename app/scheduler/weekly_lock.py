from datetime import datetime
from zoneinfo import ZoneInfo

from app.database.mongo import weekly_report_lock


def current_week():

    now = datetime.now(ZoneInfo("Asia/Kolkata"))

    year, week, _ = now.isocalendar()

    return f"{year}-W{week}"


def weekly_report_sent():

    week = current_week()

    record = weekly_report_lock.find_one({

        "week": week

    })

    return record is not None


def mark_weekly_report_sent():

    week = current_week()

    weekly_report_lock.update_one(

        {

            "week": week

        },

        {

            "$set": {

                "sent": True

            }

        },

        upsert=True

    )
