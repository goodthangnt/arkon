/**
 * Which places a person may choose for new content. This only decides what the
 * forms offer; the server checks every request again. Buttons on something that
 * exists already use the `can_edit` that the server sends with it.
 */

export type Role = "viewer" | "contributor" | "knowledge_manager" | "admin";

/** The right to view one knowledge type in one department, and what else the person may do there. */
export type Grant = {
  department_id: string;
  department_name: string;
  knowledge_type_id: string;
  knowledge_type_slug: string;
  knowledge_type_name: string;
  /** Upload, change and review. In a stored grant the role decides what it allows. */
  can_upload: boolean;
  /** Send documents that wait for an approval. Only in the rights of the signed-in person. */
  can_submit?: boolean;
};

export type AccessUser = { role: Role; grants: Grant[] };

function uploadGrants(user: AccessUser): Grant[] {
  return user.role === "knowledge_manager" ? user.grants.filter((g) => g.can_upload) : [];
}

/** Where a person may add documents, with or without an approval by somebody else. */
function documentGrants(user: AccessUser): Grant[] {
  return user.role === "contributor" ? user.grants.filter((g) => g.can_submit) : uploadGrants(user);
}

export function hasAnyAccess(user: AccessUser): boolean {
  return user.role === "admin" || user.grants.length > 0;
}

export function canUploadAnywhere(user: AccessUser): boolean {
  return user.role === "admin" || uploadGrants(user).length > 0;
}

export function canAddDocuments(user: AccessUser): boolean {
  return user.role === "admin" || documentGrants(user).length > 0;
}

function departmentsIn<T extends { id: string }>(grants: Grant[], departments: T[], typeId?: string): T[] {
  const allowed = new Set(
    grants.filter((g) => !typeId || g.knowledge_type_id === typeId).map((g) => g.department_id),
  );
  return departments.filter((d) => allowed.has(d.id));
}

function typesIn<T extends { id: string }>(grants: Grant[], types: T[], departmentIds: string[]): T[] {
  const allows = (typeId: string, departmentId?: string) =>
    grants.some((g) => g.knowledge_type_id === typeId && (!departmentId || g.department_id === departmentId));
  return types.filter((type) =>
    departmentIds.length ? departmentIds.every((d) => allows(type.id, d)) : allows(type.id),
  );
}

/** The departments for wiki pages and skills, with a type only those that allow this type. */
export function uploadDepartments<T extends { id: string }>(
  user: AccessUser, departments: T[], typeId?: string,
): T[] {
  return user.role === "admin" ? departments : departmentsIn(uploadGrants(user), departments, typeId);
}

/** The types for wiki pages and skills, with departments only those allowed in all of them. */
export function uploadTypes<T extends { id: string }>(
  user: AccessUser, types: T[], departmentIds: string[] = [],
): T[] {
  return user.role === "admin" ? types : typesIn(uploadGrants(user), types, departmentIds);
}

/** Like `uploadDepartments`, for documents: contributors may add them too. */
export function documentDepartments<T extends { id: string }>(
  user: AccessUser, departments: T[], typeId?: string,
): T[] {
  return user.role === "admin" ? departments : departmentsIn(documentGrants(user), departments, typeId);
}

/** Like `uploadTypes`, for documents: contributors may add them too. */
export function documentTypes<T extends { id: string }>(
  user: AccessUser, types: T[], departmentIds: string[] = [],
): T[] {
  return user.role === "admin" ? types : typesIn(documentGrants(user), types, departmentIds);
}

/**
 * Whether rights allow a skill, before a switch for the person. A skill without
 * department and type is for everybody; with only one of them it is not ready.
 */
export function grantsAllowSkill(
  has: (departmentId: string, typeId: string) => boolean,
  skill: { department_ids?: string[]; knowledge_type_id?: string | null },
): boolean {
  const departments = skill.department_ids ?? [];
  const typeId = skill.knowledge_type_id;
  if (departments.length === 0 && !typeId) return true;
  return !!typeId && departments.some((d) => has(d, typeId));
}

/** Whether a person may create wiki pages in a scope. Only admins may in the global one. */
export function canCreateIn(user: AccessUser, scope: { scope_type: string; scope_id: string | null }): boolean {
  if (user.role === "admin") return true;
  return !!scope.scope_id && uploadDepartments(user, [{ id: scope.scope_id }]).length > 0;
}
