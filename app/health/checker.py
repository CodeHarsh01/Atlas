from pathlib import Path

from app.config.settings import load_settings


REQUIRED_FILES = [
    "app/config/settings.json",
    "app/config/watchlist.json",
    "app/config/telegram.json"
]

REQUIRED_SETTINGS_KEYS = [
    "capital",
    "default_period",
    "default_interval",
    "auto_add_positions",
    "max_open_positions",
    "time_stop_days",
    "cash_reserve_percent",
    "trailing_stop_atr_multiplier"
]


def run_health_check():

    print("\nRunning Health Check...\n")

    for file in REQUIRED_FILES:

        if not Path(file).exists():

            raise FileNotFoundError(

                f"Missing File : {file}"

            )

    settings = load_settings()

    for key in REQUIRED_SETTINGS_KEYS:

        if key not in settings:

            raise ValueError(

                f"Missing Setting : {key}"

            )

    print("Health Check Passed\n")