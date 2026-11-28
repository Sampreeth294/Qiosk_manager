#!/usr/bin/env python
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django
django.setup()

from core.mongodb import sync_all_data_to_mongodb, check_mongo_health

if __name__ == "__main__":
    print("Connecting to MongoDB...")
    health = check_mongo_health()
    print("MongoDB Health:", health)
    if not health.get("connected"):
        print("ERROR: Could not connect to MongoDB server.")
        sys.exit(1)

    print("Syncing all SQLite database records to MongoDB database 'qiosk_canteen_db'...")
    counts = sync_all_data_to_mongodb()
    print("Sync Successful! Migrated records:")
    for k, v in counts.items():
        print(f"  - {k}: {v}")

    updated_health = check_mongo_health()
    print("\nUpdated MongoDB Collections & Document Counts:")
    for col, count in updated_health.get("collections", {}).items():
        print(f"  - {col}: {count}")
