"""LanPrint：让局域网内的设备通过网页调用本机的 CUPS 打印机。"""
import logging

from flask import Flask

from .admin import bp as admin_bp
from .auth import Settings, configure_sessions
from .config import Config
from .views import bp


def create_app(config: Config | None = None) -> Flask:
    config = config or Config.from_env()
    config.state_dir.mkdir(parents=True, exist_ok=True)
    config.spool_dir.mkdir(parents=True, exist_ok=True)

    # 把文档转成 PDF 可能要几十秒，用时记进 journal（服务由 systemd 启动，标准错误就是日志），
    # 嫌慢的时候有数可查
    logger = logging.getLogger("lanprint")
    logger.setLevel(logging.INFO)
    logger.propagate = False  # 不然警告及以上会再由 logging 的兜底处理器输出一遍
    if not logger.handlers:
        logger.addHandler(logging.StreamHandler())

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
