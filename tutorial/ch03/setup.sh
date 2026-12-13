# hx's .gitignore keeps every .env out of the repository, so the demo's fake
# one is stored as dot-env and renamed here. Its value is not a real key.
mv "$D/shop/dot-env" "$D/shop/.env"
