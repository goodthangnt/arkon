/** Who sees a skill: everybody, or people with access to one of the departments and the type. */
export type SkillPlace = { scopeType: string; departmentIds: string[]; typeId: string };

export const emptyPlace = (isAdmin: boolean): SkillPlace =>
  ({ scopeType: isAdmin ? "global" : "department", departmentIds: [], typeId: "" });

/** From what the skill has, never from a stored label, so that saving cannot open it to everybody. */
export const placeOfSkill = (skill: { department_ids?: string[]; knowledge_type_id?: string | null }): SkillPlace => ({
  scopeType: skill.department_ids?.length || skill.knowledge_type_id ? "department" : "global",
  departmentIds: skill.department_ids ?? [],
  typeId: skill.knowledge_type_id ?? "",
});

export const isCompletePlace = (place: SkillPlace) =>
  place.scopeType !== "department" || (place.departmentIds.length > 0 && !!place.typeId);
