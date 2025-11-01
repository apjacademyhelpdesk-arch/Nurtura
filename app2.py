import os
from datetime import datetime, timezone
from functools import wraps
from flask import Flask, request, jsonify
from flask_cors import CORS
from dotenv import load_dotenv
from flask import Flask, request, jsonify
from flask_cors import CORS



load_dotenv()


app = Flask(__name__)
CORS(app)  # allow frontend to connect

# Temporary in-memory storage (replace with Supabase later)
tasks = [
    {"id": 1, "title": "Brush Teeth", "status": "pending"},
    {"id": 2, "title": "Pack School Bag", "status": "pending"}
]

@app.route("/tasks", methods=["GET"])
def get_tasks():
    return jsonify(tasks)

@app.route("/tasks", methods=["POST"])
def add_task():
    data = request.json
    new_task = {
        "id": len(tasks) + 1,
        "title": data["title"],
        "status": "pending"
    }
    tasks.append(new_task)
    return jsonify(new_task), 201

@app.route("/tasks/<int:task_id>", methods=["PATCH"])
def update_task(task_id):
    for task in tasks:
        if task["id"] == task_id:
            task["status"] = request.json.get("status", task["status"])
            return jsonify(task)
    return jsonify({"error": "Task not found"}), 404

@app.route("/", methods=["GET"])
def home():
    return {"message": "Nurtura Backend is running!"}

if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))