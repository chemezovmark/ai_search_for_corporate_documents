"""Create local Compose secrets once, without overwriting existing configuration."""
import os
import secrets
from pathlib import Path

if __name__ == "__main__":
    path = Path(".env")
    fd = os.open(path,os.O_CREAT | os.O_EXCL | os.O_WRONLY,0o600)
    with os.fdopen(fd,"w") as stream:
        stream.write("POSTGRES_PASSWORD="+secrets.token_hex(24)+"\n")
        stream.write("ADMIN_PASSWORD="+secrets.token_urlsafe(24)+"\n")
    print("Создан .env. Пароль для входа под admin указан в ADMIN_PASSWORD.")
