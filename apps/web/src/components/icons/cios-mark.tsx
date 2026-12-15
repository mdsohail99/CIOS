export interface CiosMarkProps {
  size?: number;
  className?: string;
}

export function CiosMark({ size = 28, className = '' }: CiosMarkProps) {
  return (
    <img
      src="/icons/icon-192.png"
      alt=""
      aria-hidden="true"
      width={size}
      height={size}
      className={`shrink-0 rounded-lg object-cover ${className}`.trim()}
      style={{ width: size, height: size }}
    />
  );
}
