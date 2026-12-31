import assert from "node:assert/strict";
import { test } from "node:test";
import { canCreateIn, canUploadAnywhere, hasAnyAccess, uploadDepartments, uploadTypes } from "./access.ts";

const departments = [{ id: "A" }, { id: "B" }, { id: "C" }];
const types = [{ id: "s" }, { id: "t" }];
const grant = (pair, can_upload = true) => ({ department_id: pair[0], knowledge_type_id: pair[1], can_upload });
const user = (role, ...grants) => ({ role, grants });
const ids = (list) => list.map((x) => x.id).join("");

test("one pair allows only this department with this type", () => {
  const manager = user("knowledge_manager", grant("As"), grant("Bt", false));
  assert.equal(ids(uploadDepartments(manager, departments)), "A");
  assert.equal(ids(uploadDepartments(manager, departments, "t")), "");
  assert.equal(ids(uploadTypes(manager, types)), "s");
  assert.equal(ids(uploadTypes(manager, types, ["B"])), "");
  assert.equal(canUploadAnywhere(manager), true);
});

test("the choice of a type limits the departments, and the reverse", () => {
  const manager = user("knowledge_manager", grant("As"), grant("Bs"), grant("Bt"));
  assert.equal(ids(uploadDepartments(manager, departments)), "AB");
  assert.equal(ids(uploadDepartments(manager, departments, "s")), "AB");
  assert.equal(ids(uploadDepartments(manager, departments, "t")), "B");
  assert.equal(ids(uploadTypes(manager, types, ["B"])), "st");
  assert.equal(ids(uploadTypes(manager, types, ["A", "B"])), "s");
});

test("two departments with different types have no common type", () => {
  const manager = user("knowledge_manager", grant("As"), grant("Bt"));
  assert.equal(ids(uploadTypes(manager, types)), "st");
  assert.equal(ids(uploadTypes(manager, types, ["A", "B"])), "");
});

test("a viewer uploads nowhere, even with a stored upload right", () => {
  const viewer = user("viewer", grant("As"));
  assert.equal(ids(uploadDepartments(viewer, departments)), "");
  assert.equal(ids(uploadTypes(viewer, types)), "");
  assert.equal(canUploadAnywhere(viewer), false);
  assert.equal(hasAnyAccess(viewer), true);
  assert.equal(hasAnyAccess(user("viewer")), false);
});

test("an admin may choose everything without grants", () => {
  const admin = user("admin");
  assert.equal(ids(uploadDepartments(admin, departments, "s")), "ABC");
  assert.equal(ids(uploadTypes(admin, types, ["A", "C"])), "st");
  assert.equal(canUploadAnywhere(admin), true);
  assert.equal(hasAnyAccess(admin), true);
});

test("pages can be created where one type may be uploaded", () => {
  const scope = (id) => ({ scope_type: id ? "department" : "global", scope_id: id });
  const manager = user("knowledge_manager", grant("As"), grant("Bs", false));
  assert.deepEqual(["A", "B", null].map((id) => canCreateIn(manager, scope(id))), [true, false, false]);
  assert.equal(canCreateIn(user("admin"), scope(null)), true);
});
