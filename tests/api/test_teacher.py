"""Milestone 3: teacher classes, joining, assigning, roster and privacy."""

import pytest

from tests.conftest import bearer
from tests.pdf_factory import SYLLABUS, make_pdf

pytestmark = pytest.mark.db

PDF = make_pdf([SYLLABUS])
PREFS = {
    "learningStyle": "visual",
    "learningPace": "fast",
    "mediaPreference": "text",
    "additionalPreferences": "PRIVATE-NOTE",
}


async def _user(api, role: str) -> tuple[str, dict]:
    _, auth = await api.verified_user(role=role)
    return auth["accessToken"], auth["user"]


async def _class(api):
    """A teacher and a student in their class: (t_token, teacher, s_token, student)."""
    t_token, teacher = await _user(api, "teacher")
    s_token, student = await _user(api, "student")
    res = await api.client.post(
        "/users/join-class", headers=bearer(s_token), json={"classCode": teacher["classCode"]}
    )
    assert res.status_code == 201, res.text
    return t_token, teacher, s_token, student


async def test_teacher_has_class_code_and_students_do_not(api):
    _, teacher = await _user(api, "teacher")
    _, student = await _user(api, "student")
    assert teacher["classCode"] and len(teacher["classCode"]) == 8
    assert student["classCode"] is None


async def test_lookup_and_join(api):
    t_token, teacher = await _user(api, "teacher")
    s_token, _ = await _user(api, "student")
    code = teacher["classCode"]

    res = await api.client.get(f"/classes/lookup?code={code.lower()}", headers=bearer(s_token))
    assert res.status_code == 200
    assert res.json()["teacherName"] == teacher["name"]
    assert "email" not in res.json()

    res = await api.client.post(
        "/users/join-class", headers=bearer(s_token), json={"classCode": f" {code} "}
    )
    assert res.status_code == 201
    again = await api.client.post(
        "/users/join-class", headers=bearer(s_token), json={"classCode": code}
    )
    assert again.status_code == 409 and again.json()["code"] == "ALREADY_JOINED"

    mine = (await api.client.get("/users/classes", headers=bearer(s_token))).json()
    assert [c["teacherName"] for c in mine] == [teacher["name"]]


async def test_join_errors(api):
    t_token, teacher = await _user(api, "teacher")
    s_token, _ = await _user(api, "student")
    p_token, _ = await _user(api, "parent")

    bad = await api.client.post(
        "/users/join-class", headers=bearer(s_token), json={"classCode": "NOPE1234"}
    )
    assert bad.status_code == 404 and bad.json()["code"] == "CLASS_NOT_FOUND"
    lookup = await api.client.get("/classes/lookup?code=NOPE1234", headers=bearer(s_token))
    assert lookup.status_code == 404
    short = await api.client.post(
        "/users/join-class", headers=bearer(s_token), json={"classCode": "a"}
    )
    assert short.status_code == 422
    for token in (t_token, p_token):  # only students join classes
        res = await api.client.post(
            "/users/join-class", headers=bearer(token), json={"classCode": teacher["classCode"]}
        )
        assert res.status_code == 403
    assert (await api.client.post("/users/join-class", json={"classCode": "X"})).status_code == 401


async def test_leave_class(api):
    _, teacher, s_token, _ = await _class(api)
    res = await api.client.delete(f"/users/classes/{teacher['_id']}", headers=bearer(s_token))
    assert res.status_code == 204
    again = await api.client.delete(f"/users/classes/{teacher['_id']}", headers=bearer(s_token))
    assert again.status_code == 404
    bad = await api.client.delete("/users/classes/not-an-id", headers=bearer(s_token))
    assert bad.status_code == 404


async def test_upload_with_assignment_and_student_library(api):
    t_token, teacher, s_token, student = await _class(api)
    res = await api.client.post(
        "/curriculum/create",
        headers=bearer(t_token),
        data={"title": "Cells", "description": "", "assignedTo": student["_id"]},
        files={"file": ("cells.pdf", PDF, "application/pdf")},
    )
    assert res.status_code == 201, res.text
    cid = res.json()["_id"]

    library = (await api.client.get("/curriculum", headers=bearer(s_token))).json()
    assert [c["_id"] for c in library] == [cid]
    assert library[0]["assignedByTeacherName"] == teacher["name"]
    assert library[0]["isOwner"] is False

    # The student can read, open and personalize it, but not delete it.
    assert (await api.client.get(f"/curriculum/{cid}", headers=bearer(s_token))).status_code == 200
    assert (
        await api.client.get(f"/curriculum/{cid}/file", headers=bearer(s_token))
    ).status_code == 200
    res = await api.client.delete(f"/curriculum/{cid}", headers=bearer(s_token))
    assert res.status_code == 403 and res.json()["code"] == "NOT_OWNER"
    enroll = await api.client.post(f"/curriculum/{cid}/enroll", headers=bearer(s_token), json=PREFS)
    assert enroll.status_code == 202, enroll.text


async def test_upload_assignment_errors(api):
    t_token, _, s_token, student = await _class(api)
    outsider_token, outsider = await _user(api, "student")

    def form(assigned):
        return {"title": "Cells", "description": "", "assignedTo": assigned}

    files = {"file": ("cells.pdf", PDF, "application/pdf")}
    res = await api.client.post(
        "/curriculum/create", headers=bearer(t_token), data=form(outsider["_id"]), files=files
    )
    assert res.status_code == 422 and res.json()["code"] == "NOT_IN_CLASS"
    res = await api.client.post(
        "/curriculum/create", headers=bearer(t_token), data=form("garbage"), files=files
    )
    assert res.status_code == 422
    res = await api.client.post(
        "/curriculum/create", headers=bearer(s_token), data=form(student["_id"]), files=files
    )
    assert res.status_code == 403
    # Nothing was stored by the rejected uploads.
    assert (await api.client.get("/curriculum", headers=bearer(t_token))).json() == []
    assert (await api.client.get("/curriculum", headers=bearer(outsider_token))).json() == []


async def test_assign_existing_material(api):
    t_token, _, s_token, student = await _class(api)
    cid = (await api.upload(t_token, PDF)).json()["_id"]
    assert (await api.client.get(f"/curriculum/{cid}", headers=bearer(s_token))).status_code == 404

    body = {"studentIds": [student["_id"]]}
    res = await api.client.post(f"/curriculum/{cid}/assign", headers=bearer(t_token), json=body)
    assert res.status_code == 200, res.text
    again = await api.client.post(f"/curriculum/{cid}/assign", headers=bearer(t_token), json=body)
    assert again.status_code == 200  # idempotent
    assert (await api.client.get(f"/curriculum/{cid}", headers=bearer(s_token))).status_code == 200

    # Errors: not a teacher, not the owner, empty list, missing material
    res = await api.client.post(f"/curriculum/{cid}/assign", headers=bearer(s_token), json=body)
    assert res.status_code == 403
    other_token, _ = await _user(api, "teacher")
    res = await api.client.post(f"/curriculum/{cid}/assign", headers=bearer(other_token), json=body)
    assert res.status_code == 404
    res = await api.client.post(
        f"/curriculum/{cid}/assign", headers=bearer(t_token), json={"studentIds": []}
    )
    assert res.status_code == 422
    res = await api.client.post(
        "/curriculum/000000000000000000000000/assign", headers=bearer(t_token), json=body
    )
    assert res.status_code == 404


async def test_roster_and_student_detail_hide_preferences(api):
    t_token, _, s_token, student = await _class(api)
    cid = (await api.upload(t_token, PDF, title="Cells")).json()["_id"]
    await api.client.post(
        f"/curriculum/{cid}/assign", headers=bearer(t_token), json={"studentIds": [student["_id"]]}
    )
    # The student's own upload is invisible to the teacher.
    await api.upload(s_token, PDF, title="My private notes")

    roster = (await api.client.get("/curriculum/teacher/students", headers=bearer(t_token))).json()
    assert roster == [
        {
            "studentId": student["_id"],
            "name": student["name"],
            "joinedAt": roster[0]["joinedAt"],
            "totalAssigned": 1,
            "completedCount": 0,
        }
    ]

    await api.client.post(f"/curriculum/{cid}/enroll", headers=bearer(s_token), json=PREFS)
    await api.app.state.jobs.wait_idle()
    res = await api.client.get(
        f"/curriculum/teacher/students/{student['_id']}", headers=bearer(t_token)
    )
    assert res.status_code == 200
    detail = res.json()
    assert [i["title"] for i in detail["items"]] == ["Cells"]
    item = detail["items"][0]
    assert item["generationStatus"] == "ready" and item["overallProgress"] == 0
    text = res.text
    for private in ("PRIVATE-NOTE", "learningStyle", "preferences", "avatar", "My private notes"):
        assert private not in text


async def test_teacher_routes_access_control(api):
    t_token, _, s_token, student = await _class(api)
    other_token, _ = await _user(api, "teacher")
    loner_token, loner = await _user(api, "student")

    assert (
        await api.client.get("/curriculum/teacher/students", headers=bearer(s_token))
    ).status_code == 403
    assert (await api.client.get("/curriculum/teacher/students")).status_code == 401
    assert (
        await api.client.get("/curriculum/teacher/students", headers=bearer(other_token))
    ).json() == []
    for sid in (loner["_id"], "nonsense"):
        res = await api.client.get(f"/curriculum/teacher/students/{sid}", headers=bearer(t_token))
        assert res.status_code == 404
    res = await api.client.get(
        f"/curriculum/teacher/students/{student['_id']}", headers=bearer(other_token)
    )
    assert res.status_code == 404


async def test_remove_student_unassigns_material(api):
    t_token, _, s_token, student = await _class(api)
    cid = (await api.upload(t_token, PDF)).json()["_id"]
    await api.client.post(
        f"/curriculum/{cid}/assign", headers=bearer(t_token), json={"studentIds": [student["_id"]]}
    )
    res = await api.client.delete(
        f"/curriculum/teacher/students/{student['_id']}", headers=bearer(t_token)
    )
    assert res.status_code == 204
    assert (
        await api.client.get("/curriculum/teacher/students", headers=bearer(t_token))
    ).json() == []
    assert (await api.client.get("/curriculum", headers=bearer(s_token))).json() == []
    again = await api.client.delete(
        f"/curriculum/teacher/students/{student['_id']}", headers=bearer(t_token)
    )
    assert again.status_code == 404
