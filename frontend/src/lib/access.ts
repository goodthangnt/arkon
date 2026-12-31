/**
 * Which places a person may choose for new content. This only decides what the
 * forms offer; the server checks every request again. Buttons on something that
 * exists already use the `can_edit` that the server sends with it.
 */

export type Role = "viewer" | "knowledge_manager" | "admin";

/** The right to view, or to view and upload, one knowledge type in one department. */
export type Grant = {
  department_id: string;
  department_name: string;
  knowledge_type_id: string;
  knowledge_type_slug: string;
  knowledge_type_name: string;
  can_upload: boolean;
};

export type AccessUser = { role: Role; grants: Grant[] };

function uploadGrants(user: AccessUser): Grant[] {
  return user.role === "knowledge_manager" ? user.grants.filter((g) => g.can_upload) : [];
}

export function hasAnyAccess(user: AccessUser): boolean {
  return user.role === "admin" || user.grants.length > 0;
}

export function canUploadAnywhere(user: AccessUser): boolean {
  return user.role === "admin" || uploadGrants(user).length > 0;
}

/** The departments a person may upload to, with a type only those that allow this type. */
export function uploadDepartments<T extends { id: string }>(
  user: AccessUser, departments: T[], typeId?: string,
): T[] {
  if (user.role === "admin") return departments;
  const allowed = new Set(
    uploadGrants(user).filter((g) => !typeId || g.knowledge_type_id === typeId).map((g) => g.department_id),
  );
  return departments.filter((d) => allowed.has(d.id));
}

/** The types a person may upload, with departments only those allowed in all of them. */
export function uploadTypes<T extends { id: string }>(
  user: AccessUser, types: T[], departmentIds: string[] = [],
): T[] {
  if (user.role === "admin") return types;
  const grants = uploadGrants(user);
  const allows = (typeId: string, departmentId?: string) =>
    grants.some((g) => g.knowledge_type_id === typeId && (!departmentId || g.department_id === departmentId));
  return types.filter((type) =>
    departmentIds.length ? departmentIds.every((d) => allows(type.id, d)) : allows(type.id),
  );
}

/** Whether a person may create wiki pages in a scope. Only admins may in the global one. */
export function canCreateIn(user: AccessUser, scope: { scope_type: string; scope_id: string | null }): boolean {
  if (user.role === "admin") return true;
  return !!scope.scope_id && uploadDepartments(user, [{ id: scope.scope_id }]).length > 0;
}
