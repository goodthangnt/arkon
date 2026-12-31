"use client";

import { useState, useRef, useMemo } from "react";
import { api, ApiError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { 
  Dialog, 
  DialogContent, 
  DialogDescription, 
  DialogFooter, 
  DialogHeader, 
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";
import { useI18n } from "@/lib/i18n/provider";

type BulkAddTagsToSkillsDialogProps = {
  skillIds: string[];
  allTags: string[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSuccess: () => void;
};

export function BulkAddTagsToSkillsDialog({ 
  skillIds, 
  allTags,
  open, 
  onOpenChange, 
  onSuccess 
}: BulkAddTagsToSkillsDialogProps) {
  const { t } = useI18n();
  const [loading, setLoading] = useState(false);
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  const [tagInput, setTagInput] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);

  const handleSave = async () => {
    if (selectedTags.length === 0 || skillIds.length === 0) return;

    try {
      setLoading(true);
      
      await api("/api/skills/bulk/tags", {
        method: "POST",
        body: { 
          skill_ids: skillIds,
          tags: selectedTags 
        }
      });

      setSelectedTags([]);
      setTagInput("");
      onSuccess();
      onOpenChange(false);
    } catch (error) {
      const reason = error instanceof ApiError ? error.message : t("Unknown error");
      alert(t("Failed to add tags to skills: {error}", { error: reason }));
    } finally {
      setLoading(false);
    }
  };

  const toggleTag = (tag: string) => {
    if (selectedTags.includes(tag)) {
      setSelectedTags(selectedTags.filter(item => item !== tag));
    } else {
      setSelectedTags([...selectedTags, tag]);
      setTagInput("");
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter" || e.key === ",") {
      e.preventDefault();
      const val = tagInput.trim().toLowerCase();
      // Allow adding new tags or selecting existing ones
      if (val && !selectedTags.includes(val)) {
        setSelectedTags([...selectedTags, val]);
        setTagInput("");
      }
    } else if (e.key === "Backspace" && !tagInput && selectedTags.length > 0) {
      setSelectedTags(selectedTags.slice(0, -1));
    }
  };

  const filteredSuggestions = useMemo(() => {
    if (!tagInput) return [];
    return allTags.filter(tag => 
      tag.toLowerCase().includes(tagInput.toLowerCase()) && 
      !selectedTags.includes(tag)
    ).slice(0, 5);
  }, [allTags, tagInput, selectedTags]);

  return (
    <Dialog open={open} onOpenChange={(o) => {
      onOpenChange(o);
      if (!o) {
        setSelectedTags([]);
        setTagInput("");
      }
    }}>
      <DialogContent className="sm:max-w-[450px]">
        <DialogHeader>
          <DialogTitle>
            {skillIds.length === 1
              ? t("Add Tags to {n} Skill", { n: skillIds.length })
              : t("Add Tags to {n} Skills", { n: skillIds.length })}
          </DialogTitle>
          <DialogDescription>
            {t("Enter or select tags. These will be added to all selected skills.")}
          </DialogDescription>
        </DialogHeader>

        <div className="py-4 grid gap-2 relative">
          <Label>{t("Tags")}</Label>
          <div 
            className={cn(
              "flex flex-wrap gap-1.5 p-2 min-h-[42px] border border-border rounded-md bg-secondary/5 transition-all cursor-text",
              "focus-within:border-primary focus-within:ring-1 focus-within:ring-primary/20 focus-within:bg-background"
            )}
            onClick={() => inputRef.current?.focus()}
          >
            {selectedTags.map(tag => (
              <Badge 
                key={tag}
                variant="secondary" 
                className="pl-2 pr-1.5 py-0.5 h-7 text-[12px] font-medium border-primary/30 bg-primary/5 text-primary rounded-full flex items-center gap-1"
              >
                {tag}
                <button 
                  type="button" 
                  onClick={(e) => { e.stopPropagation(); toggleTag(tag); }}
                  className="w-4 h-4 rounded-full bg-primary/10 hover:bg-destructive hover:text-white transition-all flex items-center justify-center ml-0.5"
                >
                  <span className="material-symbols-outlined" style={{ fontSize: '8px' }}>close</span>
                </button>
              </Badge>
            ))}
            <input
              ref={inputRef}
              type="text"
              className="flex-1 bg-transparent border-none outline-none text-sm min-w-[120px] py-0.5"
              placeholder={selectedTags.length === 0 ? t("Type to add or search...") : ""}
              value={tagInput}
              onChange={(e) => setTagInput(e.target.value)}
              onKeyDown={handleKeyDown}
            />
          </div>

          {/* Suggestions Dropdown */}
          {filteredSuggestions.length > 0 && (
            <div className="absolute top-full left-0 right-0 mt-1 border border-border rounded-md bg-card shadow-xl z-20 overflow-hidden">
              {filteredSuggestions.map(tag => (
                <div 
                  key={tag}
                  onClick={() => toggleTag(tag)}
                  className="px-3 py-2 text-sm hover:bg-primary/10 hover:text-primary cursor-pointer transition-colors"
                >
                  {tag}
                </div>
              ))}
            </div>
          )}
        </div>

        <DialogFooter>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>{t("Cancel")}</Button>
          <Button disabled={loading || selectedTags.length === 0} onClick={handleSave}>
            {loading ? t("Adding...") : t("Add Tags")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
