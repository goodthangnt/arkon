"use client"

import * as React from "react"
import { Check, Minus } from "lucide-react"
import { cn } from "@/lib/utils"

export interface CheckboxProps
  extends Omit<React.InputHTMLAttributes<HTMLInputElement>, "onChange"> {
  onCheckedChange?: (checked: boolean) => void
  /** Some, but not all, of the things that it stands for are chosen. */
  indeterminate?: boolean
}

const Checkbox = React.forwardRef<HTMLInputElement, CheckboxProps>(
  ({ className, onCheckedChange, indeterminate = false, ...props }, ref) => {
    const input = React.useRef<HTMLInputElement>(null)
    React.useImperativeHandle(ref, () => input.current!)
    React.useEffect(() => {
      if (input.current) input.current.indeterminate = indeterminate
    })
    return (
      <div className="relative flex items-center justify-center">
        <input
          type="checkbox"
          ref={input}
          className={cn(
            "peer h-4 w-4 shrink-0 rounded-sm border border-primary appearance-none cursor-pointer ring-offset-background focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50 checked:bg-primary indeterminate:bg-primary",
            className
          )}
          onChange={(e) => onCheckedChange?.(e.target.checked)}
          {...props}
        />
        <Check
          className="absolute h-3 w-3 text-primary-foreground pointer-events-none opacity-0 peer-checked:opacity-100 peer-indeterminate:opacity-0 transition-opacity"
          strokeWidth={3}
        />
        <Minus
          className="absolute h-3 w-3 text-primary-foreground pointer-events-none opacity-0 peer-indeterminate:opacity-100 transition-opacity"
          strokeWidth={3}
        />
      </div>
    )
  }
)
Checkbox.displayName = "Checkbox" // i18n-ignore: component name for developers

export { Checkbox }
