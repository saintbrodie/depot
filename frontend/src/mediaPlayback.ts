let current: HTMLMediaElement | undefined;

export function claimPlayback(player: HTMLMediaElement) {
  if (current && current !== player) current.pause();
  current = player;
}
