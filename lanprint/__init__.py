"""LanPrint：让局域网内的设备通过网页调用本机的 CUPS 打印机。"""
from flask import Flask

from .admin import bp as admin_bp
from .auth import Settings, configure_sessions
from .config import Config
from .views import bp


def create_app(config: Config | None = None) -> Flask:
    config = config or Config.from_env()
    config.state_dir.mkdir(parents=True, exist_ok=True)
    config.spool_dir.mkdir(parents=True, exist_ok=True)

    app = Flask(__name__)
    app.config["LANPRINT"] = config
    app.config["LANPRINT_SETTINGS"] = Settings.load(
        config.state_dir / "settings.json", config.access_code, config.admin_password
    )
    app.config["MAX_CONTENT_LENGTH"] = config.max_file_mb * 1024 * 1024
    # 任务名就是中文文件名，JSON 里保持原样，调试时可直接阅读
    app.json.ensure_ascii = False

    configure_sessions(app, config.state_dir)
    app.register_blueprint(bp)
    app.register_blueprint(admin_bp)
    return app
