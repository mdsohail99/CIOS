export type ButtonTier = 'primary' | 'soft' | 'ghost' | 'pill' | 'secondary' | 'danger';

export const BUTTON_TIER_CLASS: Record<ButtonTier, string> = {
  primary: 'btn-primary',
  soft: 'btn-soft',
  ghost: 'btn-ghost',
  pill: 'btn-pill',
  secondary: 'btn-secondary',
  danger: 'btn-danger',
};
