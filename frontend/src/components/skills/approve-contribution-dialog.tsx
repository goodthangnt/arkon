"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { api } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";
import type { PendingContribution } from "./pending-contributions-sidebar";
import { isCompletePlace, type SkillPlace } from "./skill-place";
import { SkillScopeFields } from "./skill-scope-fields";

/**
 * The last step before a contribution becomes a skill. For a new skill the
 * reviewer sees who will get it, and can change that or add what is missing.
 * An existing skill keeps its departments and type.
 */
export function ApproveContributionDialog({ contribution, onClose, onApproved }: {
  contribution: PendingContribution;
  onClose: () => void;
  onApproved: () => void;
}) {
  const { t } = useI18n();
  const isNew = !contribution.skill_id;
  const [place, setPlace] = useState<SkillPlace>({
    scopeType: contribution.scope_type,
    departmentIds: contribution.scope_ids ?? [],
    typeId: contribution.proposed_knowledge_type_id ?? "",
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const approve = async () => {
    setBusy(true);
    setError("");
    const limited = place.scopeType === "department";
    try {
      await api(`/api/skill-contributions/${contribution.id}/approve`, {
        method: "POST",
        ...(isNew && {
          body: {
            final_scope_type: place.scopeType,
            final_scope_ids: limited ? place.departmentIds : [],
            final_knowledge_type_id: limited ? place.typeId : null,
          },
        }),
      });
      onApproved();
    } catch (err) {
      setError(t("Approval failed: {error}", { error: err instanceof Error ? err.message : t("Unknown error") }));
      setBusy(false);
    }
  };

  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent className="sm:max-w-md max-h-[calc(100dvh-2rem)] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="text-xl break-words pr-6">{t("Approve “{title}”", { title: contribution.title })}</DialogTitle>
          <DialogDescription>
            {isNew
              ? t("Check who gets this new skill. Assistants can use it right after the approval.")
              : t("The change becomes the new version of the skill. Its departments and knowledge type stay the same.")}
          </DialogDescription>
        </DialogHeader>
        {isNew && <div className="grid gap-4"><SkillScopeFields idPrefix="approve" place={place} onChange={setPlace} /></div>}
        {error && <p role="alert" className="text-destructive text-sm bg-destructive/10 px-3 py-2 rounded-lg">{error}</p>}
        <div className="flex justify-end gap-2">
          <Button variant="outline" disabled={busy} onClick={onClose}>{t("Cancel")}</Button>
          <Button disabled={busy || (isNew && !isCompletePlace(place))} onClick={approve}>{t("Approve & Merge")}</Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
