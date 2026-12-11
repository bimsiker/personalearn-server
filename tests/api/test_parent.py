"""Milestone 3: parent child profiles, uploading for a child, child-mode learning."""

import pytest

from app.models import Child, QuizAttempt, UserCurriculum
from tests.conftest import bearer
from tests.pdf_factory import SYLLABUS, make_pdf

pytestmark = pytest.mark.db

PDF = make_pdf([SYLLABUS])
PREFS = {"learningStyle": "reading", "learningPace": "slow", "mediaPreference": "text"}
CHILD = {"name": "  Ada   Lovelace ", "avatarColor": "#1f9d68"}


async def _parent(api) -> str:
    _, auth = await api.verified_user(role="parent")
    return auth["accessToken"]


async def _child(api, token: str, body: dict | None = None) -> dict:
    res = await api.client.post("/parent/children", headers=bearer(token), json=body or CHILD)
    assert res.status_code == 201, res.text
    return res.json()


async def _upload_for(api, token: str, child_id: str, title: str = "Fractions") -> str:
    res = await api.client.post(
        "/curriculum/create",
        headers=bearer(token),
        data={"title": title, "description": "", "childId": child_id},
        files={"file": ("f.pdf", PDF, "application/pdf")},
    )
    assert res.status_code == 201, res.text
    return res.json()["_id"]


async def test_child_crud(api):
    token = await _parent(api)
    assert (await api.client.get("/parent/children", headers=bearer(token))).json() == []
    child = await _child(api, token)
    assert child["name"] == "Ada Lovelace" and child["avatarColor"] == "#1f9d68"
    assert child["totalAssigned"] == 0 and "email" not in child

    cid = child["childId"]
    res = await api.client.patch(
        f"/parent/children/{cid}", headers=bearer(token), json={"name": "Ada"}
    )
    assert res.status_code == 200 and res.json()["name"] == "Ada"
    assert res.json()["avatarColor"] == "#1f9d68"
    got = await api.client.get(f"/parent/children/{cid}", headers=bearer(token))
    assert got.json()["name"] == "Ada"
    listed = (await api.client.get("/parent/children", headers=bearer(token))).json()
    assert [c["childId"] for c in listed] == [cid]

    assert (
        await api.client.delete(f"/parent/children/{cid}", headers=bearer(token))
    ).status_code == 204
    assert (
        await api.client.get(f"/parent/children/{cid}", headers=bearer(token))
    ).status_code == 404


async def test_child_validation_and_limits(api):
    token = await _parent(api)
    for body in ({"name": "", "avatarColor": "#000000"}, {"name": "A", "avatarColor": "red"}, {}):
        res = await api.client.post("/parent/children", headers=bearer(token), json=body)
        assert res.status_code == 422
    for i in range(10):
        await _child(api, token, {"name": f"Kid {i}", "avatarColor": "#000000"})
    res = await api.client.post("/parent/children", headers=bearer(token), json=CHILD)
    assert res.status_code == 409 and res.json()["code"] == "TOO_MANY_CHILDREN"


async def test_only_parents_and_only_their_own_children(api):
    token = await _parent(api)
    other = await _parent(api)
    _, student = await api.verified_user(role="student")
    s_token = student["accessToken"]
    child = await _child(api, token)
    cid = child["childId"]

    assert (await api.client.get("/parent/children", headers=bearer(s_token))).status_code == 403
    assert (await api.client.get("/parent/children")).status_code == 401
    for method, url in (
        ("GET", f"/parent/children/{cid}"),
        ("PATCH", f"/parent/children/{cid}"),
        ("DELETE", f"/parent/children/{cid}"),
        ("GET", f"/parent/children/{cid}/curricula"),
        ("GET", f"/curriculum?childId={cid}"),
    ):
        res = await api.client.request(method, url, headers=bearer(other), json={"name": "X"})
        assert res.status_code == 403, (method, url, res.text)
    for bad in ("nonsense", "000000000000000000000000"):
        res = await api.client.get(f"/parent/children/{bad}", headers=bearer(token))
        assert res.status_code == 404 and res.json()["code"] == "CHILD_NOT_FOUND"
    # A student can't use child mode at all.
    res = await api.client.get(f"/curriculum?childId={cid}", headers=bearer(s_token))
    assert res.status_code == 403
    # Nor upload for a child.
    res = await api.client.post(
        "/curriculum/create",
        headers=bearer(s_token),
        data={"title": "X", "childId": cid},
        files={"file": ("f.pdf", PDF, "application/pdf")},
    )
    assert res.status_code == 403
    # Another parent can't upload for this child.
    res = await api.client.post(
        "/curriculum/create",
        headers=bearer(other),
        data={"title": "X", "childId": cid},
        files={"file": ("f.pdf", PDF, "application/pdf")},
    )
    assert res.status_code == 403


async def test_child_mode_learning_loop(api):
    token = await _parent(api)
    ada = (await _child(api, token))["childId"]
    bob = (await _child(api, token, {"name": "Bob", "avatarColor": "#3a6ea5"}))["childId"]
    material = await _upload_for(api, token, ada)
    own = (await api.upload(token, PDF, title="Parent's own")).json()["_id"]

    # Child mode library: only what was set for that child.
    ada_lib = (await api.client.get(f"/curriculum?childId={ada}", headers=bearer(token))).json()
    assert [c["_id"] for c in ada_lib] == [material]
    assert (await api.client.get(f"/curriculum?childId={bob}", headers=bearer(token))).json() == []
    res = await api.client.get(f"/curriculum/{own}?childId={ada}", headers=bearer(token))
    assert res.status_code == 404
    res = await api.client.get(f"/curriculum/{material}?childId={bob}", headers=bearer(token))
    assert res.status_code == 404

    # Personalize as Ada.
    res = await api.client.post(
        f"/curriculum/{material}/enroll?childId={ada}", headers=bearer(token), json=PREFS
    )
    assert res.status_code == 202, res.text
    assert res.json()["childId"] == ada
    await api.app.state.jobs.wait_idle()
    course = (
        await api.client.get(
            f"/curriculum/{material}/user-curriculum?childId={ada}", headers=bearer(token)
        )
    ).json()
    assert course["generationStatus"] == "ready"
    # The parent's own view of the same material has no course; Ada's library shows one.
    res = await api.client.get(f"/curriculum/{material}/user-curriculum", headers=bearer(token))
    assert res.status_code == 404
    lib = (await api.client.get(f"/curriculum?childId={ada}", headers=bearer(token))).json()
    assert lib[0]["hasLesson"] is True

    # Learn: course-id routes work for the parent's session.
    ucid = course["_id"]
    lesson = await api.client.get(f"/user-curricula/{ucid}/lessons/1/1", headers=bearer(token))
    assert lesson.status_code == 200
    answer = await api.client.post(
        f"/curriculum/{ucid}/attempt",
        headers=bearer(token),
        json={"moduleNumber": 1, "lessonNumber": 1, "quizIndex": 0, "selectedIndex": 0},
    )
    assert answer.status_code == 200
    done = await api.client.post(
        f"/user-curricula/{ucid}/lessons/1/1/complete", headers=bearer(token)
    )
    assert done.status_code == 200

    # The parent sees Ada's progress.
    items = (
        await api.client.get(f"/parent/children/{ada}/curricula", headers=bearer(token))
    ).json()
    assert items[0]["curriculumId"] == material and items[0]["overallProgress"] > 0
    kids = (await api.client.get("/parent/children", headers=bearer(token))).json()
    assert {k["name"]: k["totalAssigned"] for k in kids} == {"Ada Lovelace": 1, "Bob": 0}

    # Deleting Ada removes her course and quiz history; the upload stays with the parent.
    assert (
        await api.client.delete(f"/parent/children/{ada}", headers=bearer(token))
    ).status_code == 204
    assert await UserCurriculum.find({"learner.type": "child"}).count() == 0
    assert await QuizAttempt.find({"learner.type": "child"}).count() == 0
    assert await Child.find({"name": "Bob"}).count() == 1
    mine = (await api.client.get("/curriculum", headers=bearer(token))).json()
    assert {c["_id"] for c in mine} == {material, own}
