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

// Chaque cadeau tombe une seule fois puis reste posé dans le tapis de neige, en deux petits tas sur les
// côtés, là où le contenu ne les cache pas. `offset` : décalage en pixels depuis le bord du tas, pour qu'un
// paquet empilé reste centré sur celui du dessous quelle que soit la largeur. `on` : le paquet sur lequel il
// se pose. Positions fixes : même pile à chaque ouverture.
type PileGift = {
  pile: "left" | "right";
  offset: number;
  size: number;
  tilt: number;
  spin: number;
  delay: number;
  on?: number;
};
const PILE: PileGift[] = [
  { pile: "left", offset: 0, size: 20, tilt: -2, spin: -14, delay: 3 },
  { pile: "left", offset: 26, size: 15, tilt: 3, spin: 18, delay: 10 },
  { pile: "left", offset: 4, size: 13, tilt: 2, spin: 12, delay: 18, on: 0 },
  { pile: "right", offset: 0, size: 14, tilt: -3, spin: -16, delay: 13 },
  { pile: "right", offset: 18, size: 21, tilt: 1, spin: 15, delay: 6 },
  { pile: "right", offset: 22, size: 14, tilt: -2, spin: -12, delay: 24, on: 4 },
];
// Le dessin fait 1,1 fois sa largeur en hauteur, et le dessus du couvercle est à 6/22 de cette hauteur :
// un paquet empilé se pose donc à 0,8 fois la largeur de celui du dessous, nœud écrasé derrière lui.
const GIFT_PILE = PILE.map((gift, index) => ({
  ...gift,
  left: gift.pile === "left" ? `calc(3% + ${gift.offset}px)` : `calc(88% + ${gift.offset}px)`,
  bottom: gift.on === undefined ? "0px" : `${Math.round(PILE[gift.on].size * 0.8)}px`,
  colors: GIFT_COLORS[index % GIFT_COLORS.length],
}));

/**
 * Flocons qui tombent derrière le contenu en se balançant, et un tapis de neige collé au bas de la zone
 * visible, où s'empilent quelques cadeaux ; le parent doit être positionné et isolé (`isolate`).
 */
export function Snowfall() {
  return (
    // `overflow-clip` et non `overflow-hidden` : ce dernier piégerait le tapis, qui ne resterait plus en bas de l'écran.
    <div
      className="sdk-snowfall pointer-events-none absolute inset-0 -z-10 flex flex-col overflow-clip"
      aria-hidden="true"
    >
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
      <div className="sdk-snowbank">
        <svg viewBox="0 0 100 30" preserveAspectRatio="none" className="sdk-snowbank-back">
          <path d="M0 30 V14 C8 8 16 12 24 10 C34 7 42 13 52 11 C62 9 70 6 80 10 C88 13 94 9 100 11 V30 Z" />
        </svg>
        {GIFT_PILE.map((gift, index) => (
          <span
            key={index}
            className="sdk-gift"
            style={
              {
                left: gift.left,
                bottom: gift.bottom,
                "--gift-size": `${gift.size}px`,
                "--gift-tilt": `${gift.tilt}deg`,
                "--gift-spin": `${gift.spin}deg`,
                "--gift-delay": `${gift.delay}s`,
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
        <svg viewBox="0 0 100 30" preserveAspectRatio="none" className="sdk-snowbank-front">
          <path d="M0 30 V24 C10 21 20 25 32 23 C46 21 58 25 72 23 C84 21 92 24 100 22 V30 Z" />
        </svg>
      </div>
    </div>
  );
}
