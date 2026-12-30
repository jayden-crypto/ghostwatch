/** The Ghostwatch mark, in the colour of the text around it. */
export function BrandMark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 256 256" aria-hidden="true" fill="currentColor" className={className}>
      <path
        fillRule="evenodd"
        d="M64 8H192A56 56 0 0 1 248 64V192A56 56 0 0 1 192 248H64A56 56 0 0 1 8 192V64A56 56 0 0 1 64 8Z M60 112A68 68 0 0 1 196 112V190A34 34 0 0 1 128 190A34 34 0 0 1 60 190Z"
      />
      <path d="M98 92H158A16 16 0 0 1 158 124H98A16 16 0 0 1 98 92Z" />
    </svg>
  );
}
