"""User-approved chat captures, project instructions, and task batches."""
import re
from urllib.parse import urlsplit

from planning import TEST_WORK, normalize
from workday import change_task, task_text
from projects import create_project


def project_instruction(saved, project, instruction, at):
    project = project.strip(' "\'')
    if not project or len(project) > 90 or TEST_WORK.search(project):
        raise ValueError("Give the project a name under 91 characters.")
    if len(instruction) > 2000:
        raise ValueError("Keep project instructions under 2,001 characters.")
    entity, _ = create_project(saved, project, at)
    entity.update(instructions=instruction, updated_at=at.isoformat())
    key = normalize(project)
    projects = saved.setdefault("project_instructions", {})
    # Keep a revision even when instructions are cleared, for concurrent edits.
    projects[key] = {"project": project, "text": instruction, "updated_at": at.isoformat()}
    return key


def project_command(command):
    creation = re.fullmatch(r"(?:add|create|start|make) (?:a |an |the )?(?:new )?project(?: (?:called|named))?\s+(.+)",command,re.I)
    if creation:
        return 'create_project', {'project':creation[1].strip(' \"\'')}
    batch = re.fullmatch(r"add (?:these )?tasks (?:to|for|in) (?:project )?(.+?):\s*(.+)", command, re.I | re.S)
    if batch:
        project = batch[1].strip(' "\'')
        titles = [re.sub(r"^(?:[-*•]|\d+[.)])\s+", "", part.strip())
                  for part in re.split(r"[;\n]+", batch[2]) if part.strip()]
        if not project or len(project) > 90 or TEST_WORK.search(project):
            raise ValueError("Give the project a name under 91 characters.")
        if not 2 <= len(titles) <= 15 or any(not title or len(title) > 180 or TEST_WORK.search(title) for title in titles):
            raise ValueError("List 2–15 work tasks separated by semicolons or new lines.")
        return "batch", {"project": project, "titles": list(dict.fromkeys(titles))}
    instructions = re.fullmatch(
        r"(?:remember for|save (?:ongoing )?instructions for) (?:project )?([^:\n]+):\s*(.+)", command, re.I | re.S)
    if instructions:
        return "instructions", {"project": instructions[1].strip(' "\''), "text": instructions[2].strip()}
    return None


def existing_project_tasks(saved, project):
    return {normalize(task["title"]): task for task in saved.get("tasks", {}).values()
            if task["status"] != "deleted" and normalize(task["project"]) == normalize(project)}


def preview_batch(saved, project, titles):
    existing = existing_project_tasks(saved, project)
    seen = set()
    rows = []
    for title in titles:
        key = normalize(title)
        if key in seen:
            continue
        task = existing.get(key)
        rows.append({"title": task["title"] if task else title, "existing": task["status"] if task else None})
        seen.add(key)
    return {"project": project, "rows": rows}


def apply_batch(saved, batch, at):
    create_project(saved,batch['project'],at)
    preview = preview_batch(saved, batch["project"], [item["title"] for item in batch["rows"]])
    count = 0
    for row in preview["rows"]:
        if row["existing"] is None:
            change_task(saved, {"action": "add", "project": batch["project"], "title": row["title"]}, at)
            count += 1
    return count


def chat_capture(saved, value, at):
    url = urlsplit(task_text(value, "url", 500))
    match = re.fullmatch(r"(?:/g/[\w-]+)?/c/([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})/?", url.path, re.I)
    if url.scheme != "https" or url.netloc not in {"chatgpt.com", "chat.openai.com"} or not match:
        raise ValueError("Open an individual ChatGPT conversation before using Send to Jarvis.")
    ident = match[1].lower()
    title = task_text(value, "title", 180) or "ChatGPT conversation"
    excerpt = task_text(value, "text", 12000)
    override = task_text(value, "commitment", 180)
    project = task_text(value, "project", 90)
    if TEST_WORK.search(override + " " + project) or override and not re.search(r"\w", override):
        raise ValueError("Give this commitment a short work title.")
    if not excerpt:
        raise ValueError("Select the work text you want to capture.")
    records = saved.setdefault("captured_chats", {})
    record = records.setdefault(ident, {"id": ident, "title": title, "url": "https://chatgpt.com" + url.path.rstrip("/"),
                                       "excerpts": [], "task_ids": []})
    item = next((row for row in record["excerpts"] if normalize(row["text"]) == normalize(excerpt)), None)
    if item is None:
        item = {"text": excerpt, "captured_at": at.isoformat()}
        record["excerpts"].append(item)
        record.update(title=title, last_captured_at=item["captured_at"])
        reply = "Captured this chat locally." if len(record["excerpts"]) == 1 else "Updated the saved chat."
    else:
        reply = "This excerpt is already captured."
    if override:
        item["override"] = override
    if project:
        item["project"] = project
    author = value.get("author")
    if author in ("user", "assistant", "mixed"):
        item["author"] = author
    return ident, item["captured_at"], reply


def capture_summaries(saved):
    return sorted(({key: record[key] for key in ("id", "title", "url", "last_captured_at", "task_ids")} |
                   {"excerpt_count": len(record["excerpts"])} for record in saved.get("captured_chats", {}).values()),
                  key=lambda record: record["last_captured_at"], reverse=True)
