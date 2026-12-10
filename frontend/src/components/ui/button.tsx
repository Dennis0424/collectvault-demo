import { cva } from "class-variance-authority";

export const buttonStyles = cva("button", {
  variants: { variant: { primary: "button-primary", secondary: "button-secondary" } },
  defaultVariants: { variant: "primary" },
});
