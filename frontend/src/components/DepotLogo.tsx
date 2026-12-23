import React from 'react';

interface Props {
  size?: number;
  showWordmark?: boolean;
  showSubtitle?: boolean;
  subtitle?: string;
}

/**
 * Renders the custom Depot mark / horizontal wordmark logo assets.
 */
export const DepotLogo: React.FC<Props> = ({
  size = 30,
  showWordmark = true,
}) => {
  if (!showWordmark) {
    return (
      <img
        src="/depot-logo.png?v=3"
        alt="Depot"
        width={size}
        height={size}
        style={{
          width: size,
          height: size,
          objectFit: 'contain',
          display: 'block',
          flexShrink: 0,
        }}
      />
    );
  }

  return (
    <img
      src="/depot-wordmark.png?v=2"
      alt="Depot"
      height={size}
      style={{
        height: size,
        width: 'auto',
        display: 'block',
        flexShrink: 0,
      }}
    />
  );
};
