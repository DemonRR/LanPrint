import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    printer: str | None  # CUPS 队列名；None 表示使用 CUPS 的系统默认队列
    state_dir: Path  # 设置文件和会话密钥
    spool_dir: Path  # 上传文件的临时目录
    max_file_mb: int
    access_code: str  # 只在首次启动时当作访问密码，之后以后台里保存的为准
    access_hint: str  # 输入访问密码时显示的提示语
    admin_password: str  # 只在首次启动时当作后台密码；留空则随机生成并写入日志
    office_timeout: int  # LibreOffice 转换 Office 文档的超时时间（秒）

    @classmethod
    def from_env(cls) -> "Config":
        default_state = "/var/lib/lanprint" if os.name == "posix" else "state"
        state_dir = Path(os.environ.get("LANPRINT_STATE_DIR") or default_state)
        return cls(
            printer=os.environ.get("LANPRINT_PRINTER", "").strip() or None,
            state_dir=state_dir,
            spool_dir=Path(os.environ.get("LANPRINT_SPOOL_DIR") or state_dir / "spool"),
            max_file_mb=int(os.environ.get("LANPRINT_MAX_FILE_MB", "50")),
            access_code=os.environ.get("LANPRINT_ACCESS_CODE", "").strip(),
            access_hint=os.environ.get("LANPRINT_ACCESS_HINT", "").strip(),
            admin_password=os.environ.get("LANPRINT_ADMIN_PASSWORD", "").strip(),
            office_timeout=int(os.environ.get("LANPRINT_OFFICE_TIMEOUT", "180")),
        )
