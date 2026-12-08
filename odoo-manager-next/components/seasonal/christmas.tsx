import type { CSSProperties } from "react";

/**
 * Bonnet enfilé en biais sur le coin haut droit d'un logo, la pointe retombant sur le côté
 * (placement : `.sdk-season-hat-christmas`) ; le parent doit être positionné.
 */
export function ChristmasHat() {
  return (
    <svg viewBox="0 0 40 32" aria-hidden="true" className="sdk-season-hat sdk-season-hat-christmas">
      <path
        d="M5 25 C6 13 13 5 21 4.5 C28 4 33 8 34.5 16 C32 13.5 29.5 12.5 27.5 14 C29.5 17.5 30.5 21.5 31 25 Z"
        fill="#d72f2f"
      />
      <path d="M27.5 14 C29.5 12.5 32 13.5 34.5 16 C33.5 10 29 6.5 24 6 C27.5 8 28.5 11 27.5 14 Z" fill="#a91f22" />
      <path
        d="M9 22 C10 14.5 14 9.5 19 7.5"
        fill="none"
        stroke="#fff"
        strokeOpacity="0.28"
        strokeWidth="1.3"
        strokeLinecap="round"
      />
      <path
        d="M2.5 24 Q18 19.5 33.5 24 Q35.5 27 33.5 30 Q18 25.5 2.5 30 Q0.5 27 2.5 24 Z"
        fill="#fff"
        stroke="#000"
        strokeOpacity="0.12"
      />
      <circle cx="34.5" cy="17.5" r="3.6" fill="#fff" stroke="#000" strokeOpacity="0.12" />
    </svg>
  );
}

// Positions fixes plutôt qu'aléatoires : même rendu à chaque ouverture et pendant le prérendu. Trois plans
// de profondeur : au fond les flocons sont petits, lents et pâles, devant ils sont plus gros et plus vifs.
const SNOWFLAKES = Array.from({ length: 28 }, (_, index) => {
  const spread = (index * 0.618034) % 1;
  const depth = index % 3;
  return {
    left: `${(spread * 100).toFixed(1)}%`,
    size: `${2 + depth * 1.5 + (index % 2)}px`,
    opacity: (0.45 + depth * 0.25).toFixed(2),
    duration: `${16 - depth * 4 + ((index * 7) % 4)}s`,
    delay: `-${((index * 3.7) % 14).toFixed(1)}s`,
    drift: `${(index % 2 ? 1 : -1) * (6 + ((index * 5) % 14))}px`,
    sway: `${3 + ((index * 3) % 3)}s`,
  };
});

// Boîte, couvercle un ton plus sombre et ruban : une petite palette de papiers cadeaux.
const GIFT_COLORS = [
  { box: "#d72f2f", lid: "#b92428", ribbon: "#f2c94c" },
  { box: "#2f8f5b", lid: "#257549", ribbon: "#f4f4f4" },
  { box: "#4a7fd4", lid: "#3c6bb8", ribbon: "#eef2f9" },
  { box: "#f4efe6", lid: "#e3d9c8", ribbon: "#d72f2f" },
  { box: "#e7b43c", lid: "#cf9c2c", ribbon: "#2f8f5b" },
];

// Peu de cadeaux, et lents : de petites touches parmi les flocons, pas une averse.
const GIFTS = Array.from({ length: 6 }, (_, index) => {
  const spread = (index * 0.618034 + 0.17) % 1;
  return {
    left: `${(6 + spread * 88).toFixed(1)}%`,
    size: `${14 + (index % 3) * 3}px`,
    duration: `${18 + ((index * 5) % 8)}s`,
    delay: `-${((index * 6.1) % 24).toFixed(1)}s`,
    sway: `${3.5 + (index % 3)}s`,
    colors: GIFT_COLORS[index % GIFT_COLORS.length],
  };
});

/**
 * Flocons qui tombent derrière le contenu en se balançant, avec quelques petits cadeaux parmi eux ;
 * le parent doit être positionné et isolé (`isolate`).
 */
export function Snowfall() {
  return (
    <div className="sdk-snowfall pointer-events-none absolute inset-0 -z-10 overflow-hidden" aria-hidden="true">
      {SNOWFLAKES.map((flake, index) => (
        <span
          key={index}
          className="sdk-snowflake"
          style={
            {
              left: flake.left,
              "--flake-size": flake.size,
              "--flake-opacity": flake.opacity,
              "--flake-duration": flake.duration,
              "--flake-delay": flake.delay,
              "--flake-drift": flake.drift,
              "--flake-sway": flake.sway,
            } as CSSProperties
          }
        />
      ))}
      {GIFTS.map((gift, index) => (
        <span
          key={`gift-${index}`}
          className="sdk-gift"
          style={
            {
              left: gift.left,
              "--gift-size": gift.size,
              "--gift-duration": gift.duration,
              "--gift-delay": gift.delay,
              "--gift-sway": gift.sway,
            } as CSSProperties
          }
        >
          <svg viewBox="0 0 20 22" className="sdk-gift-shape">
            <path d="M10 6 C6.5 1 2.5 2 3.6 4.8 C4.4 6.6 7.6 6.6 10 6 Z" fill={gift.colors.ribbon} />
            <path d="M10 6 C13.5 1 17.5 2 16.4 4.8 C15.6 6.6 12.4 6.6 10 6 Z" fill={gift.colors.ribbon} />
            <rect x="2" y="9" width="16" height="12" rx="1.2" fill={gift.colors.box} />
            <rect x="1" y="6" width="18" height="4" rx="1" fill={gift.colors.lid} />
            <rect x="8.6" y="6" width="2.8" height="15" fill={gift.colors.ribbon} />
            <circle cx="10" cy="6" r="1.5" fill={gift.colors.ribbon} />
            <g fill="none" stroke="#000" strokeOpacity="0.12">
              <rect x="2" y="9" width="16" height="12" rx="1.2" />
              <rect x="1" y="6" width="18" height="4" rx="1" />
            </g>
          </svg>
        </span>
      ))}
    </div>
  );
}
