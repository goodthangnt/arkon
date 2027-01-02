import { cn } from "@/lib/utils";

export function Icon({ name, className }: { name: string; className?: string }) {
  return <span aria-hidden className={cn("material-symbols-outlined shrink-0 text-[20px]", className)}>{name}</span>;
}

/** A button that shows only an icon, large enough for a finger on small screens. */
export function IconButton({
  icon, label, active, className, ...props
}: { icon: string; label: string; active?: boolean } & React.ComponentProps<"button">) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      className={cn(
        "grid size-8 shrink-0 place-items-center rounded-md text-muted-foreground outline-none max-md:size-10",
        "hover:bg-muted hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50",
        active && "bg-accent text-primary",
        className,
      )}
      {...props}
    >
      <Icon name={icon} />
    </button>
  );
}
