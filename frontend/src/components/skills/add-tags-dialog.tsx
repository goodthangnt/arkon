"use client";

import { useState } from "react";
import { api, ApiError } from "@/lib/api";
import { useI18n } from "@/lib/i18n/provider";
import { Button } from "@/components/ui/button";
import { 
  Dialog, 
  DialogContent, 
  DialogDescription, 
  DialogFooter, 
  DialogHeader, 
  DialogTitle,
  DialogTrigger
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

type AddTagsDialogProps = {
  onTagsAdded: () => void;
};

export function AddTagsDialog({ onTagsAdded }: AddTagsDialogProps) {
  const [isOpen, setIsOpen] = useState(false);
  const { t } = useI18n();
  const [loading, setLoading] = useState(false);
  const [inputValue, setInputValue] = useState("");

  const handleSave = async () => {
    if (!inputValue.trim()) return;

    try {
      setLoading(true);
      const tagNames = inputValue.split(",").map(tag => tag.trim()).filter(Boolean);
      
      await api("/api/tags/bulk", {
        method: "POST",
        body: { names: tagNames }
      });

      setIsOpen(false);
      setInputValue("");
      onTagsAdded();
    } catch (error) {
      const reason = error instanceof ApiError ? error.message : t("Unknown error");
      alert(t("Failed to add tags: {error}", { error: reason }));
    } finally {
      setLoading(false);
    }
  };

  // Only allow: a-z, A-Z, 0-9, _, -, ,, and space
  const handleChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const val = e.target.value;
    const filtered = val.replace(/[^a-zA-Z0-9_\- ,]/g, "");
    setInputValue(filtered);
  };

  return (
    <Dialog open={isOpen} onOpenChange={setIsOpen}>
      <DialogTrigger 
        render={
          <Button className="h-8 bg-primary text-primary-foreground hover:bg-primary/90 shadow-sahara">
            <span className="material-symbols-outlined text-sm mr-1">add</span>
            {t("Add Tags")}
          </Button>
        }
      />
      <DialogContent className="sm:max-w-[400px]">
        <DialogHeader>
          <DialogTitle>{t("Add New Tags")}</DialogTitle>
          <DialogDescription>
            {t("Enter tag names separated by commas (e.g. ai, bot, tool-1).")}
          </DialogDescription>
        </DialogHeader>

        <div className="py-4">
          <Label htmlFor="tag-input">{t("Tag Names")}</Label>
          <Input 
            id="tag-input"
            placeholder={t("tag1, tag2, tag3...")}
            value={inputValue}
            onChange={handleChange}
            className="mt-2"
            autoFocus
          />
          <p className="text-[10px] text-muted-foreground mt-2 italic">
            {t("* Allowed characters: letters, numbers, underscore, hyphen, and comma.")}
          </p>
        </div>

        <DialogFooter>
          <Button variant="ghost" onClick={() => setIsOpen(false)}>{t("Cancel")}</Button>
          <Button disabled={loading || !inputValue.trim()} onClick={handleSave}>
            {loading ? t("Saving...") : t("Save Tags")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
