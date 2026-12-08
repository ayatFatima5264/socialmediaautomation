// Shared brand lockup for Xelobot. The supplied asset is a wide horizontal
// logo, so `size` is its HEIGHT and the width is derived from the real aspect
// ratio. Single source of truth for the app sidebar, auth screen, marketing
// header/footer and loader.
//
// The mark is the real brand asset (/public/xelobot-logo.png) rather than a
// hand-drawn SVG copy, so there is one file to change when the logo changes and
// no second version to drift out of step. The favicons are generated from the
// mark in that same file. The asset name is versioned so a returning browser
// that cached the old placeholder under /logo.png cannot keep serving it.
//
// `height` is set as an attribute as well as a style so the element reserves
// space before the image loads and nothing shifts around it. The dark logo is
// always placed on a light surface (or a white "brand chip" inside the navy
// sidebar) so it stays legible.
export default function Logo({ size = 36, className = '', alt = 'Xelobot' }) {
  return (
    <img
      src="/xelobot-logo.png"
      height={size}
      alt={alt}
      className={className}
      style={{ height: size, width: 'auto', maxWidth: 'none' }}
      // It is the only branding on the loader and the auth screen, so it keeps a
      // real alt rather than being hidden from screen readers.
      decoding="async"
    />
  )
}
