from flask import Flask, request, jsonify
from flask_cors import CORS
from datetime import datetime
import uuid

app = Flask(__name__)
CORS(app)

# Mock DB (replace with Supabase)
USERS = []
TASKS = []
TASK_SESSIONS = []


# ---- AUTH ----
@app.route("/login", methods=["POST"])
def login():
    data = request.json
    email = data.get("email")
    role = data.get("role")
    user = {"id": str(uuid.uuid4()), "email": email, "role": role}
    USERS.append(user)
    return jsonify({"message": "Login successful", "user": user})


# ---- PARENT: Assign Task ----
@app.route("/tasks", methods=["POST","GET"])
def assign_task():
    data = request.json
    task = {
        "id": str(uuid.uuid4()),
        "title": data["title"],
        "description": data.get("description", ""),
        "assigned_to": data["student_id"],
        "created_by": data["parent_id"],
        "scheduled_date": data.get("scheduled_date", str(datetime.now().date()))
    }
    TASKS.append(task)
    return jsonify({"message": "Task assigned", "task": task})


# ---- STUDENT: View Tasks ----
@app.route("/tasks/<student_id>", methods=["GET"])
def get_tasks(student_id):
    student_tasks = [t for t in TASKS if t["assigned_to"] == student_id]
    return jsonify(student_tasks)


# ---- STUDENT: Start Task ----
@app.route("/tasks/start", methods=["POST"])
def start_task():
    data = request.json
    session = {
        "id": str(uuid.uuid4()),
        "task_id": data["task_id"],
        "student_id": data["student_id"],
        "start_time": datetime.now(),
        "status": "in_progress"
    }
    TASK_SESSIONS.append(session)
    return jsonify({"message": "Task started", "session": session})


# ---- STUDENT: Finish Task ----
@app.route("/tasks/finish", methods=["POST"])
def finish_task():
    data = request.json
    session_id = data["session_id"]
    emotion = data["emotion"]
    
    for session in TASK_SESSIONS:
        if session["id"] == session_id:
            session["end_time"] = datetime.now()
            session["status"] = "completed"
            session["duration"] = str(session["end_time"] - session["start_time"])
            session["emotion"] = emotion
            session["badges"] = {"stars": "⭐", "success": "🏆"}
            return jsonify({"message": "Task completed!", "session": session})
    
    return jsonify({"error": "Session not found"}), 404


# ---- PARENT: Monitor Progress ----
@app.route("/monitor/<student_id>", methods=["GET"])
def monitor(student_id):
    sessions = [s for s in TASK_SESSIONS if s["student_id"] == student_id]
    return jsonify(sessions)


if __name__ == "__main__":
    app.run(debug=True)


