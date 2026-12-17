"""生成仅供本地 Langfuse 使用的独立凭证，已有配置绝不覆盖。"""
from pathlib import Path
import secrets


if __name__ == "__main__":
    target = Path(".env.langfuse")
    keys = ("DB_PASS", "CH_PASS", "S3_PASS", "REDIS_PASS", "LF_ENCRYPTION", "LF_SALT", "AUTH_SECRET")
    values = {k: secrets.token_hex(32) for k in keys}
    values.update(LF_EMAIL="admin@supportflow.local", LF_PASSWORD="Sf1!" + secrets.token_hex(16),
                  LF_PUBLIC="pk-lf-" + secrets.token_hex(16), LF_SECRET="sk-lf-" + secrets.token_hex(32))
    with target.open("x", encoding="utf8") as f:
        for k, v in values.items():
            f.write(f"{k}={v}\n")

