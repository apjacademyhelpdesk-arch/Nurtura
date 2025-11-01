import os
from datetime import datetime, timezone
from functools import wraps
from flask import Flask, request, jsonify
from flask_cors import CORS
from dotenv import load_dotenv

# Supabase client
from supabase import create_client
from supabase.lib.client_options import ClientOptions

load_dotenv()

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY")
STORAGE_BUCKET = os.getenv("STORAGE_BUCKET", "nurtura-attachments")

if not SUPABASE_URL or not SUPABASE_SERVICE_ROLE_KEY:
    raise RuntimeError("Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY in env")

# initialize server-side client (service role)
supabase = create_client(
    SUPABASE_URL,
    SUPABASE_SERVICE_ROLE_KEY,
    options=ClientOptions(auto_refresh_token=False, persist_session=False),
)

app = Flask(__name__)
CORS(app)


# ---------------------------
# Helpers: auth & permissions
# ---------------------------
def get_user_from_token():
    """Extract Bearer token and validate with Supabase auth.get_user(token).
       Returns dict { user, profile } or (None, error_message, status_code)."""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None, ("Missing or invalid Authorization header", 401)

    token = auth.split(" ", 1)[1].strip()
    try:
        resp = supabase.auth.get_user(token)  # validates JWT with Supabase
    except Exception as e:
        return None, (f"Auth verify error: {str(e)}", 401)

    # resp.data may contain 'user' depending on client version
    user = None
    try:
        user = resp.data.get("user") if getattr(resp, "data", None) else resp.get("user")
    except Exception:
        user = None

    if not user:
        return None, ("Invalid token or user not found", 401)

    # fetch profile from our 'profiles' table
    profile_resp = supabase.table("profiles").select("*").eq("id", user["id"]).maybe_single().execute()
    profile = getattr(profile_resp, "data", None) or profile_resp.data
    # if profile is None, return a partial user (frontend should create profile with /profiles)
    return {"user": user, "profile": profile}, None


def require_auth(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        current, err = get_user_from_token()
        if err:
            msg, code = err
            return jsonify({"error": msg}), code
        request.current_user = current
        return func(*args, **kwargs)
    return wrapper


def is_collaborator_or_self(requesting_profile, child_id):
    """Return True if requesting_profile is the child or a collaborator/parent for the child."""
    if not requesting_profile:
        return False
    if requesting_profile.get("id") == child_id:
        return True
    # check collaborators table
    r = supabase.table("collaborators").select("*").eq("child_id", child_id).eq("collaborator_id", requesting_profile["id"]).maybe_single().execute()
    coll = getattr(r, "data", None) or r.data
    return bool(coll)


# ---------------------------
# Routes
# ---------------------------

@app.route("/profiles", methods=["POST"])
@require_auth
def create_or_update_profile():
    """
    Body: { name, role, avatar_url, metadata }
    Creates or updates a profile row matching the auth user id.
    """
    body = request.json or {}
    auth_user = request.current_user["user"]
    profile_payload = {
        "id": auth_user["id"],
        "name": body.get("name", auth_user.get("user_metadata", {}).get("full_name") or ""),
        "role": body.get("role", "parent"),  # default parent: change on signup flow
        "avatar_url": body.get("avatar_url"),
        "metadata": body.get("metadata", {})
    }
    res = supabase.table("profiles").upsert(profile_payload).execute()
    return jsonify({"ok": True, "profile": res.data}), 200


@app.route("/tasks", methods=["POST"])
@require_auth
def create_task():
    """
    Create a task.
    Body JSON:
      title, description, icon, assigned_to (child id), due_date (ISO), priority, steps (json array), reward_tokens
    """
    data = request.json or {}
    profile = request.current_user.get("profile")
    if not profile or profile.get("role") not in ("parent", "mentor", "admin"):
        return jsonify({"error": "Only parent/mentor/admin can create tasks"}), 403

    task = {
        "title": data.get("title"),
        "description": data.get("description"),
        "icon": data.get("icon"),
        "assigned_to": data.get("assigned_to"),
        "created_by": profile["id"],
        "status": "pending",
        "due_date": data.get("due_date"),
        "priority": data.get("priority", 1),
        "attachments": data.get("attachments", []),
        "steps": data.get("steps", []),
        "reward_tokens": data.get("reward_tokens", 1),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "updated_at": datetime.now(timezone.utc).isoformat()
    }
    res = supabase.table("tasks").insert(task).execute()
    return jsonify({"ok": True, "task": res.data}), 201


@app.route("/tasks/<child_id>", methods=["GET"])
@require_auth
def get_tasks_for_child(child_id):
    """
    Get tasks for a child. Auth rules: child himself or a collaborator/parent/mentor may fetch.
    Query params optional: status=pending/completed, limit, offset
    """
    current_profile = request.current_user.get("profile")
    if not is_collaborator_or_self(current_profile, child_id):
        return jsonify({"error": "Not authorized to view tasks for this child"}), 403

    status = request.args.get("status")
    query = supabase.table("tasks").select("*").eq("assigned_to", child_id).order("priority", desc=False)
    if status:
        query = query.eq("status", status)
    limit = request.args.get("limit")
    if limit:
        query = query.limit(int(limit))
    resp = query.execute()
    return jsonify({"ok": True, "tasks": resp.data}), 200


@app.route("/tasks/<task_id>", methods=["PUT"])
@require_auth
def update_task(task_id):
    """
    Update task fields. If changing status to 'completed' call /complete endpoint instead to track completions.
    """
    body = request.json or {}
    profile = request.current_user.get("profile")
    # fetch existing task
    t = supabase.table("tasks").select("*").eq("id", task_id).maybe_single().execute()
    task = t.data or getattr(t, "data", None)
    if not task:
        return jsonify({"error": "Task not found"}), 404

    # check permission: only creator, collaborator or parent/mentor may update
    if profile["id"] != task.get("created_by") and profile.get("role") not in ("admin", "mentor", "parent"):
        return jsonify({"error": "Not allowed to update task"}), 403

    body["updated_at"] = datetime.now(timezone.utc).isoformat()
    res = supabase.table("tasks").update(body).eq("id", task_id).execute()
    return jsonify({"ok": True, "task": res.data}), 200


@app.route("/tasks/<task_id>/complete", methods=["POST"])
@require_auth
def complete_task(task_id):
    """
    Mark a task as completed by the current user (child). Records completion, awards tokens.
    Body (optional): notes, emotion_before, emotion_after
    """
    body = request.json or {}
    current_profile = request.current_user.get("profile")
    if not current_profile:
        return jsonify({"error": "Profile missing"}), 400

    # fetch the task
    t = supabase.table("tasks").select("*").eq("id", task_id).maybe_single().execute()
    task = t.data or getattr(t, "data", None)
    if not task:
        return jsonify({"error": "Task not found"}), 404

    # Only the assigned child (or a collaborator marking on behalf) can complete.
    if current_profile["id"] != task.get("assigned_to"):
        # allow parent/mentor to mark as completed for the child if they're collaborator
        if current_profile.get("role") not in ("parent", "mentor", "admin"):
            return jsonify({"error": "Only assigned child or collaborator can complete a task"}), 403

    # 1) update task status
    supabase.table("tasks").update({"status": "completed", "updated_at": datetime.now(timezone.utc).isoformat()}).eq("id", task_id).execute()

    # 2) insert into task_completions
    completion = {
        "task_id": task_id,
        "completed_by": current_profile["id"],
        "notes": body.get("notes"),
        "emotion_before": body.get("emotion_before"),
        "emotion_after": body.get("emotion_after"),
        "completed_at": datetime.now(timezone.utc).isoformat()
    }
    supabase.table("task_completions").insert(completion).execute()

    # 3) award tokens
    tokens_awarded = int(task.get("reward_tokens", 1) or 1)
    # upsert into user_rewards
    ur = supabase.table("user_rewards").select("*").eq("user_id", task["assigned_to"]).maybe_single().execute()
    existing = ur.data or getattr(ur, "data", None)
    if existing:
        new_total = (existing.get("tokens") or 0) + tokens_awarded
        supabase.table("user_rewards").update({"tokens": new_total, "updated_at": datetime.now(timezone.utc).isoformat()}).eq("user_id", task["assigned_to"]).execute()
    else:
        supabase.table("user_rewards").insert({"user_id": task["assigned_to"], "tokens": tokens_awarded}).execute()

    # optional: check badge awarding rules here (not implemented fully)
    return jsonify({"ok": True, "task_id": task_id, "tokens_awarded": tokens_awarded}), 200


@app.route("/templates", methods=["POST"])
@require_auth
def create_template():
    """
    Create a reusable template. Body: { name, tasks: [ {title, description, icon, reward_tokens, steps } ] }
    Saves to 'templates' table or you can use a JSON bucket; for simplicity store in a 'templates' table (you need to create it in SQL if used).
    """
    data = request.json or {}
    profile = request.current_user.get("profile")
    if profile.get("role") not in ("parent", "mentor", "admin"):
        return jsonify({"error": "Not allowed"}), 403

    template = {
        "name": data.get("name"),
        "tasks": data.get("tasks", []),
        "created_by": profile["id"],
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    # simple approach: put templates in a table called 'templates' (create that table in SQL if desired)
    res = supabase.table("templates").insert(template).execute()
    return jsonify({"ok": True, "template": res.data}), 201


@app.route("/templates/<template_id>/apply", methods=["POST"])
@require_auth
def apply_template(template_id):
    """
    Apply a template to a child. Body: { child_id }
    Copies template.tasks into tasks with assigned_to=child_id.
    """
    body = request.json or {}
    child_id = body.get("child_id")
    if not child_id:
        return jsonify({"error": "child_id required"}), 400
    profile = request.current_user.get("profile")
    # fetch template
    tpl = supabase.table("templates").select("*").eq("id", template_id).maybe_single().execute().data
    if not tpl:
        return jsonify({"error": "template not found"}), 404

    tasks_to_insert = []
    for t in tpl.get("tasks", []):
        tasks_to_insert.append({
            "title": t.get("title"),
            "description": t.get("description"),
            "icon": t.get("icon"),
            "assigned_to": child_id,
            "created_by": profile["id"],
            "status": "pending",
            "priority": t.get("priority", 1),
            "reward_tokens": t.get("reward_tokens", 1),
            "steps": t.get("steps", []),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat()
        })
    res = supabase.table("tasks").insert(tasks_to_insert).execute()
    return jsonify({"ok": True, "inserted": res.data}), 201


@app.route("/notes", methods=["POST"])
@require_auth
def add_note():
    """
    Add a mentor/therapist note for a child:
    Body: { child_id, content, private=true|false }
    """
    body = request.json or {}
    profile = request.current_user.get("profile")
    if profile.get("role") not in ("mentor", "parent", "admin"):
        return jsonify({"error": "Not allowed"}), 403
    note = {
        "child_id": body.get("child_id"),
        "author_id": profile["id"],
        "content": body.get("content"),
        "private": body.get("private", True),
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    res = supabase.table("notes").insert(note).execute()
    return jsonify({"ok": True, "note": res.data}), 201


@app.route("/emotion", methods=["POST"])
@require_auth
def emotion_checkin():
    """
    Body: { task_id?, mood (emoji or text), note? }
    """
    body = request.json or {}
    profile = request.current_user.get("profile")
    entry = {
        "user_id": profile["id"],
        "task_id": body.get("task_id"),
        "mood": body.get("mood"),
        "note": body.get("note"),
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    res = supabase.table("emotion_checkins").insert(entry).execute()
    return jsonify({"ok": True, "entry": res.data}), 201


@app.route("/upload", methods=["POST"])
@require_auth
def upload_file():
    """
    Upload an attachment to Supabase Storage.
    Request: multipart/form-data with "file" field.
    Returns public URL (can also return signed URL).
    """
    if "file" not in request.files:
        return jsonify({"error": "No file sent"}), 400
    f = request.files["file"]
    filename = f.filename
    # create a path under user folder (user id)
    profile = request.current_user.get("profile")
    path = f"{profile['id']}/{int(datetime.now().timestamp())}_{filename}"

    # Read bytes and upload
    try:
        file_bytes = f.read()
        upload = supabase.storage.from_(STORAGE_BUCKET).upload(path=path, file=file_bytes, file_options={"content-type": f.content_type, "upsert": True})
    except Exception as e:
        return jsonify({"error": f"Upload failed: {str(e)}"}), 500

    # get public url (if bucket is public) or create signed URL
    public = supabase.storage.from_(STORAGE_BUCKET).get_public_url(path)
    return jsonify({"ok": True, "path": path, "public_url": public}), 201


@app.route("/dashboard/<child_id>/summary", methods=["GET"])
@require_auth
def child_summary(child_id):
    """
    Basic summary analytics: tasks completed today, completion rate last 7 days, tokens
    """
    current_profile = request.current_user.get("profile")
    if not is_collaborator_or_self(current_profile, child_id):
        return jsonify({"error": "Not authorized"}), 403

    # completed tasks today
    today = datetime.now(timezone.utc).date()
    completed_resp = supabase.table("task_completions").select("*").eq("completed_by", child_id).gte("completed_at", f"{today}").execute()
    completed_today = len(completed_resp.data or [])

    # completion rate last 7 days
    week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    total_tasks = supabase.table("tasks").select("id").eq("assigned_to", child_id).gte("created_at", week_ago).execute()
    completed = supabase.table("task_completions").select("id").eq("completed_by", child_id).gte("completed_at", week_ago).execute()
    total = len(total_tasks.data or [])
    completed_count = len(completed.data or [])
    rate = (completed_count / total * 100) if total > 0 else 0

    # tokens
    ur = supabase.table("user_rewards").select("*").eq("user_id", child_id).maybe_single().execute()
    tokens = (ur.data or {}).get("tokens") if ur.data else 0

    return jsonify({
        "ok": True,
        "completed_today": completed_today,
        "completion_rate_7d": rate,
        "tokens": tokens
    }), 200


if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))