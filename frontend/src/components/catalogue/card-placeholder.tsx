export function CardPlaceholder({ large = false }: { large?: boolean }) {
  return (
    <div className={large ? "printing-placeholder printing-placeholder-large" : "printing-placeholder"} aria-hidden="true">
      <div className="placeholder-sleeve"><span className="brand-mark" /></div>
      {large && <span className="placeholder-caption">Card image unavailable</span>}
    </div>
  );
}
