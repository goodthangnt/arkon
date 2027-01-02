import assert from "node:assert/strict";
import { test } from "node:test";
import {
  canAddDocuments, canCreateIn, canUploadAnywhere, documentDepartments, documentTypes,
  grantsAllowSkill, hasAnyAccess, uploadDepartments, uploadTypes,
} from "./access.ts";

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

test("a contributor adds documents, but no wiki pages and skills", () => {
  const sends = (pair, can_submit = true) => ({ ...grant(pair, false), can_submit });
  const contributor = user("contributor", sends("As"), sends("Bs"), sends("Bt"), sends("Ct", false));
  assert.equal(canAddDocuments(contributor), true);
  assert.equal(ids(documentDepartments(contributor, departments)), "AB");
  assert.equal(ids(documentDepartments(contributor, departments, "t")), "B");
  assert.equal(ids(documentTypes(contributor, types, ["A", "B"])), "s");
  assert.equal(canUploadAnywhere(contributor), false);
  assert.equal(ids(uploadDepartments(contributor, departments)), "");
  assert.equal(ids(uploadTypes(contributor, types)), "");
  assert.equal(canCreateIn(contributor, { scope_type: "department", scope_id: "A" }), false);
  assert.equal(canAddDocuments(user("contributor", sends("As", false))), false);
});

test("managers and admins add documents where they upload, viewers nowhere", () => {
  const manager = user("knowledge_manager", grant("As"), grant("Bs", false));
  assert.equal(ids(documentDepartments(manager, departments)), "A");
  assert.equal(canAddDocuments(manager), true);
  assert.equal(canAddDocuments(user("viewer", { ...grant("As"), can_submit: true })), false);
  assert.equal(ids(documentTypes(user("admin"), types, ["A"])), "st");
});

test("a skill needs one matching pair, and one without a place is for everybody", () => {
  const has = (d, type) => `${d}${type}` === "As";
  const skill = (department_ids, knowledge_type_id) => ({ department_ids, knowledge_type_id });
  assert.equal(grantsAllowSkill(has, skill(["A", "B"], "s")), true);
  assert.equal(grantsAllowSkill(has, skill(["B"], "s")), false);
  assert.equal(grantsAllowSkill(has, skill(["A"], "t")), false);
  assert.equal(grantsAllowSkill(has, skill(["A"], null)), false);
  assert.equal(grantsAllowSkill(has, skill([], "s")), false);
  assert.equal(grantsAllowSkill(() => false, skill([], null)), true);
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
