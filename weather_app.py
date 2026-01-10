# %pip install python-dotenv pymongo requests  # Uncomment if you need to install these
import requests
import os
import json

try:
    from dotenv import load_dotenv
except Exception:
    # If python-dotenv isn't installed, provide a no-op load_dotenv so the script still runs
    def load_dotenv():
        return None
import pymongo
from datetime import datetime, UTC

# load_dotenv() will fail silently if no .env file exists (good for Docker)
load_dotenv()

MONGO_URI = os.getenv("MONGO_URI_WRT")
API_KEY = os.getenv("WEATHER_API_KEY")

locations_raw = os.getenv("LOCATIONS_JSON")

if locations_raw:
    try:
        LOCATIONS = json.loads(locations_raw)
        print(f"✅ Loaded {len(LOCATIONS)} locations from environment.")
    except json.JSONDecodeError as e:
        print(f"❌ Failed to parse LOCATIONS_JSON: {e}")
        exit(1)
else:
    print("❌ Error: LOCATIONS_JSON not found.")
    exit(1)

if not MONGO_URI or not API_KEY:
    # If variables aren't in .env or system environment, then we stop.
    print("❌ Error: MONGO_URI_WRT or WEATHER_API_KEY not found.")
    exit(1)

# Quick validation (without printing sensitive keys)
if not MONGO_URI or not API_KEY:
    print("❌ Error: MONGO_URI or WEATHER_API_KEY not found in .env file.")
else:
    print("✅ Environment variables loaded successfully.")

# --- CONFIG ---
DB_NAME = "prod"
COLL_NAME = "weather"

# # Define your locations (Name: (Lat, Lon))
# LOCATIONS = {
#     "PRJ-16": (48.715093, 21.248317),
#     "PRJ-15": (49.061093, 20.087783),
#     "PRJ-19": (48.745003, 19.229697),
#     "Otis": (48.250159, 19.345771)
# }

# Initialize Client
client = pymongo.MongoClient(MONGO_URI)
db = client[DB_NAME]
collection = db[COLL_NAME]

# Test connection
try:
    client.admin.command('ping')
    print("✅ MongoDB connection successful.")
except Exception as e:
    print(f"❌ MongoDB connection failed: {e}")    

# --- UPDATED TRANSFORM FUNCTION ---

from datetime import datetime, UTC

def transform_weather(data: dict, project_id: str) -> dict:
    epoch = data.get("dt")
    # Ensure we have a valid timestamp — if API doesn't provide one, fall back to current time
    if epoch is None:
        timestamp = datetime.now(UTC)
    else:
        try:
            timestamp = datetime.fromtimestamp(int(epoch), UTC)
        except Exception:
            # If epoch is invalid for any reason, fallback to now
            timestamp = datetime.now(UTC)
    utc_str = timestamp.strftime("%Y-%m-%d %H:%M:%S")

    weather = data["weather"][0] if data.get("weather") else {}
    main = data.get("main", {})
    
    # Optional fields from API
    rain = data.get("rain", {}).get("1h", 0)
    snow = data.get("snow", {}).get("1h", 0)

    return {
        "timestamp": timestamp,    # The timeField
        "metadata": {              # The metaField (Notice the name change here)
            "project": project_id,
            "coords": {
                "lat": data.get("coord", {}).get("lat"),
                "lon": data.get("coord", {}).get("lon")
            }
        },
        "values": {
            "sky": {
                "main": weather.get("main"),
                "description": weather.get("description"),
                "clouds": data.get("clouds", {}).get("all"),
            },
            "air": {
                "temp": main.get("temp"),
                "feels_like": main.get("feels_like"),
                "pressure": main.get("pressure"),
                "humidity": main.get("humidity"),
            },
            "wind": data.get("wind", {}),
            "precipitation": {
                "rain_1h_mm": rain,
                "snow_1h_mm": snow
            }
        }
    }

# --- UPDATED EXECUTION LOOP ---
prepared_documents = []

for project_id, (lat, lon) in LOCATIONS.items():
    url = f"https://api.openweathermap.org/data/2.5/weather?lat={lat}&lon={lon}&appid={API_KEY}&units=metric"
    
    try:
        response = requests.get(url)
        response.raise_for_status()
        raw_json = response.json()
        
        # Transform using our new "metadata" structure
        clean_doc = transform_weather(raw_json, project_id)
        prepared_documents.append(clean_doc)
        print(f"✅ Prepared: {project_id}")
        
    except Exception as e:
        print(f"❌ Failed {project_id}: {e}")

if prepared_documents:
    print("🔍 Checking for duplicates in MongoDB...")
    
    # Helper: normalize datetime-like values to integer epoch seconds (UTC)
    def _to_epoch_seconds(ts):
        if ts is None:
            return None
        # If already numeric, assume it's epoch seconds
        if isinstance(ts, (int, float)):
            try:
                return int(ts)
            except Exception:
                return None
        # If it's a datetime, ensure it's timezone-aware UTC before converting
        try:
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
            return int(ts.timestamp())
        except Exception:
            return None

    # We fetch the latest docs. 
    # Note: We must now project 'metadata.project' instead of just 'project'
    recent_docs = list(collection.find({}, {"metadata.project": 1, "timestamp": 1})
                       .sort("timestamp", -1)
                       .limit(len(LOCATIONS) * 2))
    
    # Build a set of (project, epoch_seconds) keys, skipping incomplete docs to avoid KeyError
    existing_keys = set()
    for d in recent_docs:
        project = d.get("metadata", {}).get("project") or d.get("project")
        ts = d.get("timestamp")
        epoch = _to_epoch_seconds(ts)
        if project is None or epoch is None:
            continue
        existing_keys.add((project, epoch))

    docs_to_insert = []
    for doc in prepared_documents:
        # Normalize to (project, epoch_seconds) key for comparison — avoids tz/microsecond issues
        project = doc.get('metadata', {}).get('project') or doc.get('project')
        epoch = _to_epoch_seconds(doc.get('timestamp'))
        if project is None or epoch is None:
            # If prepared doc lacks project or convertible timestamp, skip insertion
            print(f"⚠️ Skipping doc with incomplete key: project={project}, epoch={epoch}")
            continue
        key = (project, epoch)
        if key in existing_keys:
            continue
        docs_to_insert.append(doc)

    skipped_count = len(prepared_documents) - len(docs_to_insert)

    if docs_to_insert:
        try:
            result = collection.insert_many(docs_to_insert)
            print("\n--- MongoDB Upload Status ---")
            print(f"✅ Successfully inserted {len(result.inserted_ids)} new documents.")
            if skipped_count > 0:
                print(f"⏭️  Skipped {skipped_count} duplicates.")
        except Exception as e:
            print(f"❌ MongoDB Insertion Error: {e}")
    else:
        print(f"\n✅ All {len(prepared_documents)} documents already exist in MongoDB. Nothing to push.")
else:
    print("⚠️ No documents were prepared.")