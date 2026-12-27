import type { ReactNode, SVGProps } from "react";

type IconProps = SVGProps<SVGSVGElement> & { size?: number };

function Svg({ size = 18, children, ...rest }: IconProps & { children: ReactNode }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      {...rest}
    >
      {children}
    </svg>
  );
}

export const IconSparkle = (p: IconProps) => (
  <Svg {...p}>
    <path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8L12 3z" />
    <path d="M19 16l.8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8L19 16z" />
  </Svg>
);

export const IconCart = (p: IconProps) => (
  <Svg {...p}>
    <path d="M3 4h2.2l2.1 10.2a1.5 1.5 0 001.5 1.2h8.1a1.5 1.5 0 001.5-1.2L20 7H6" />
    <circle cx="9.5" cy="19.5" r="1.3" />
    <circle cx="17" cy="19.5" r="1.3" />
  </Svg>
);

export const IconReceipt = (p: IconProps) => (
  <Svg {...p}>
    <path d="M6 3h12v18l-2.2-1.5L13.6 21 12 19.6 10.4 21 8.2 19.5 6 21V3z" />
    <path d="M9 8h6M9 12h6M9 16h3.5" />
  </Svg>
);

export const IconUser = (p: IconProps) => (
  <Svg {...p}>
    <circle cx="12" cy="8" r="3.6" />
    <path d="M4.8 20.2c.9-3.5 3.7-5.4 7.2-5.4s6.3 1.9 7.2 5.4" />
  </Svg>
);

export const IconPlug = (p: IconProps) => (
  <Svg {...p}>
    <path d="M9 2v6M15 2v6M6 8h12v3.5a6 6 0 01-6 6 6 6 0 01-6-6V8zM12 17.5V22" />
  </Svg>
);

export const IconSend = (p: IconProps) => (
  <Svg {...p}>
    <path d="M21 3L10.5 13.5M21 3l-6.5 18-4-8.5L2 8.5 21 3z" />
  </Svg>
);

export const IconCheck = (p: IconProps) => (
  <Svg {...p}>
    <path d="M4.5 12.5l4.8 4.8L19.5 7" />
  </Svg>
);

export const IconX = (p: IconProps) => (
  <Svg {...p}>
    <path d="M6 6l12 12M18 6L6 18" />
  </Svg>
);

export const IconPlus = (p: IconProps) => (
  <Svg {...p}>
    <path d="M12 5v14M5 12h14" />
  </Svg>
);

export const IconMinus = (p: IconProps) => (
  <Svg {...p}>
    <path d="M5 12h14" />
  </Svg>
);

export const IconTrash = (p: IconProps) => (
  <Svg {...p}>
    <path d="M4 7h16M9.5 7V4.5h5V7M6.5 7l.9 12.2A1.5 1.5 0 008.9 20.6h6.2a1.5 1.5 0 001.5-1.4L17.5 7M10 11v5.5M14 11v5.5" />
  </Svg>
);

export const IconCopy = (p: IconProps) => (
  <Svg {...p}>
    <rect x="8.5" y="8.5" width="11" height="11" rx="2" />
    <path d="M15.5 8.5V6.2A1.7 1.7 0 0013.8 4.5H6.2A1.7 1.7 0 004.5 6.2v7.6a1.7 1.7 0 001.7 1.7h2.3" />
  </Svg>
);

export const IconChevronDown = (p: IconProps) => (
  <Svg {...p}>
    <path d="M6 9l6 6 6-6" />
  </Svg>
);

export const IconChevronRight = (p: IconProps) => (
  <Svg {...p}>
    <path d="M9 6l6 6-6 6" />
  </Svg>
);

export const IconClock = (p: IconProps) => (
  <Svg {...p}>
    <circle cx="12" cy="12" r="8.6" />
    <path d="M12 7.4V12l3 1.9" />
  </Svg>
);

export const IconMapPin = (p: IconProps) => (
  <Svg {...p}>
    <path d="M12 21s6.8-5.7 6.8-11A6.8 6.8 0 0012 3.2 6.8 6.8 0 005.2 10c0 5.3 6.8 11 6.8 11z" />
    <circle cx="12" cy="10" r="2.4" />
  </Svg>
);

export const IconShield = (p: IconProps) => (
  <Svg {...p}>
    <path d="M12 3l7.5 2.8v5.4c0 4.5-2.9 8.2-7.5 10-4.6-1.8-7.5-5.5-7.5-10V5.8L12 3z" />
    <path d="M8.6 12l2.4 2.4 4.5-4.8" />
  </Svg>
);

export const IconFlame = (p: IconProps) => (
  <Svg {...p}>
    <path d="M12 2.8c.6 3.4 4.8 5.2 4.8 10.1a4.8 4.8 0 01-9.6 0c0-1.6.6-3 1.6-4.3.3 1.3 1 2 1.9 2.4C11.3 8.6 12 5.8 12 2.8z" />
  </Svg>
);

export const IconLeaf = (p: IconProps) => (
  <Svg {...p}>
    <path d="M5 19c0-8 5.2-13.2 14-14 .8 8.8-5 14-14 14z" />
    <path d="M5 19c3-4.2 6.5-7.4 11-10" />
  </Svg>
);

export const IconRefresh = (p: IconProps) => (
  <Svg {...p}>
    <path d="M20 11a8 8 0 00-14.5-4.4L4 8M4 4v4h4M4 13a8 8 0 0014.5 4.4L20 16M20 20v-4h-4" />
  </Svg>
);

export const IconLogout = (p: IconProps) => (
  <Svg {...p}>
    <path d="M10 4H6.2A1.7 1.7 0 004.5 5.7v12.6A1.7 1.7 0 006.2 20H10M14.5 8l4 4-4 4M18.5 12H9" />
  </Svg>
);

export const IconMenu = (p: IconProps) => (
  <Svg {...p}>
    <path d="M4 7h16M4 12h16M4 17h16" />
  </Svg>
);

export const IconTerminal = (p: IconProps) => (
  <Svg {...p}>
    <rect x="3" y="4.5" width="18" height="15" rx="2.4" />
    <path d="M7.5 9.5l3 2.5-3 2.5M12.5 15h4" />
  </Svg>
);

export const IconAlert = (p: IconProps) => (
  <Svg {...p}>
    <path d="M12 3.8L21.2 19.5H2.8L12 3.8z" />
    <path d="M12 9.5v4.3M12 16.7v.2" />
  </Svg>
);

export const IconSearch = (p: IconProps) => (
  <Svg {...p}>
    <circle cx="11" cy="11" r="6.8" />
    <path d="M16 16l4.5 4.5" />
  </Svg>
);

export const IconChat = (p: IconProps) => (
  <Svg {...p}>
    <path d="M4 5.5h16v11H9.5L4 20.5v-15z" />
    <path d="M8.5 10.8h.1M12 10.8h.1M15.5 10.8h.1" strokeWidth={2.4} />
  </Svg>
);

export const IconBolt = (p: IconProps) => (
  <Svg {...p}>
    <path d="M13.2 2.5L5 13.4h6l-1.2 8.1 8.2-10.9h-6l1.2-8.1z" />
  </Svg>
);

export const IconLock = (p: IconProps) => (
  <Svg {...p}>
    <rect x="4.8" y="10.5" width="14.4" height="10" rx="2.2" />
    <path d="M8.2 10.5V7.8a3.8 3.8 0 017.6 0v2.7M12 14.6v2.4" />
  </Svg>
);

export const IconExternal = (p: IconProps) => (
  <Svg {...p}>
    <path d="M13 4h7v7M20 4l-9 9M18 13.5v4.3a1.7 1.7 0 01-1.7 1.7H5.7A1.7 1.7 0 014 17.8V7.2a1.7 1.7 0 011.7-1.7h4.3" />
  </Svg>
);

export const IconArrowRight = (p: IconProps) => (
  <Svg {...p}>
    <path d="M4.5 12h15M13.5 6l6 6-6 6" />
  </Svg>
);

export const IconInfo = (p: IconProps) => (
  <Svg {...p}>
    <circle cx="12" cy="12" r="8.8" />
    <path d="M12 11v5.2M12 7.6v.2" />
  </Svg>
);

export const IconKey = (p: IconProps) => (
  <Svg {...p}>
    <circle cx="8" cy="15.5" r="3.6" />
    <path d="M10.7 13L20 3.7M16.2 7.5l2.6 2.6M13.6 10.1l1.8 1.8" />
  </Svg>
);

export const IconFood = (p: IconProps) => (
  <Svg {...p}>
    <path d="M7 3v8M4.5 3v5a2.5 2.5 0 005 0V3M7 11v10M16.5 3c-1.8 1.1-2.7 3.2-2.7 6 0 1.9.9 3 2.7 3v9M16.5 3v18" />
  </Svg>
);
