import os
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, UUID, uuid5

from dotenv import load_dotenv
from flask import Flask, abort, jsonify, request
from httpx import RequestError
from postgrest import APIError
from supabase import Client, create_client
from werkzeug.exceptions import HTTPException

load_dotenv()

app = Flask(__name__)

supabase: Client = create_client(
    os.environ["SUPABASE_URL"],
    os.environ["SUPABASE_PUBLISHABLE_KEY"],
)

EVENT_FIELDS = "id,organiser_id,title,capacity,status"
REGISTRATION_FIELDS = "id,user_id,event_id,created_at"


@app.after_request
def add_cors_headers(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, HEAD, POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "*"
    return response


@app.errorhandler(HTTPException)
def handle_http_error(error):
    response = error.get_response()
    response.set_data(app.json.dumps({"error": error.description}))
    response.content_type = "application/json"
    return response


@app.errorhandler(APIError)
@app.errorhandler(RequestError)
def handle_database_error(error):
    if isinstance(error, APIError) and error.code == "42703":
        app.logger.error("Supabase request failed (%s): %s", error.code, error.message)
    else:
        app.logger.error("Supabase request failed (%s)", getattr(error, "code", type(error).__name__))
    return jsonify(error="Database request failed"), 502


def require_uuid(value, field):
    try:
        return str(UUID(value))
    except (AttributeError, TypeError, ValueError):
        abort(400, description=f"{field} must be a valid UUID")


def find_event(event_id):
    events = supabase.table("events").select(EVENT_FIELDS).eq("id", event_id).limit(1).execute().data
    if not events:
        abort(404, description="Event not found")
    return events[0]


@app.get("/")
def index():
    return jsonify(status="ok")


@app.get("/api/events")
def list_events():
    events = supabase.table("events").select(EVENT_FIELDS).order("id").execute().data
    return jsonify(events)


@app.get("/api/events/<event_id>")
def get_event(event_id):
    return jsonify(find_event(require_uuid(event_id, "event_id")))


@app.post("/api/registrations")
def create_registration():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        abort(400, description="Expected a JSON object with user_id and event_id")

    user_id = require_uuid(payload.get("user_id"), "user_id")
    event_id = require_uuid(payload.get("event_id"), "event_id")
    event = find_event(event_id)

    registrations = supabase.table("registration")
    existing = (
        registrations.select("id")
        .eq("event_id", event_id)
        .eq("user_id", user_id)
        .limit(1)
        .execute()
    )
    if existing.data:
        abort(409, description="User is already registered for this event")

    if event["capacity"] is not None:
        attendees = registrations.select("id", count="exact", head=True).eq("event_id", event_id).execute()
        if attendees.count >= event["capacity"]:
            abort(409, description="Event is full")

    # Use the same primary key for concurrent submissions of the same registration.
    registration_id = str(uuid5(NAMESPACE_URL, f"registration/{event_id}/{user_id}"))
    try:
        result = registrations.insert({
            "id": registration_id,
            "user_id": user_id,
            "event_id": event_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }).execute()
    except APIError as error:
        if error.code == "23505":
            abort(409, description="User is already registered for this event")
        if error.code == "23503":
            abort(404, description="User or event not found")
        raise

    return jsonify(result.data[0]), 201


@app.get("/api/me/registrations")
def list_user_registrations():
    user_id = require_uuid(request.args.get("user_id"), "user_id")
    rows = (
        supabase.table("registration").select(REGISTRATION_FIELDS)
        .eq("user_id", user_id).order("created_at", desc=True).execute().data
    )
    return jsonify(rows)


@app.get("/api/events/<event_id>/registrations")
def list_event_registrations(event_id):
    event_id = require_uuid(event_id, "event_id")
    find_event(event_id)
    rows = (
        supabase.table("registration").select(REGISTRATION_FIELDS)
        .eq("event_id", event_id).order("created_at").execute().data
    )
    return jsonify(rows)


if __name__ == "__main__":
    app.run()
