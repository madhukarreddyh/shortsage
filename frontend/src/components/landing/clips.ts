// Real demo data for the landing page hero. The demo clips are free
// licensed stock videos from Pexels (free for commercial use, no
// attribution required), self-hosted under public/landing/:
//   clip1: Pexels 6878202, "Bearded man podcasts with a microphone"
//          by cottonbro studio — excerpt 0:02-0:14 (12s)
//   clip2: Pexels 6892735, "Asian man recording a podcast in a home
//          studio" by cottonbro studio — excerpt 0:02-0:14 (12s)
//   clip3: Pexels 6948555, "African American woman hosting podcast"
//          by George Milton — full 10s
//   clip4: Pexels 13929848, "Young woman recording a podcast" by
//          Mizuno K — full 10s
//   clip5: Pexels 8135208, "Woman podcast host speaking into a
//          microphone" by ANTONI SHKRABA production — full 13s
//   long:  Pexels 7599884, "Caucasian woman podcasting with a
//          microphone" by cottonbro studio (full source 1:09); the
//          demo plays a 15s excerpt on loop.
// Ranges and durations are the real excerpt values; scores are the
// example scores from the design brief. Emotion tags are example
// labels from the ShortSage emotion detector; caption lines are short
// demo lines over the real clips.
export type LandingClip = {
  img: string;
  video: string;
  score: number;
  duration: string;
  range: string;
  emotion: string;
  caption: string;
};

export const LONG_VIDEO = {
  img: '/landing/long.jpg',
  video: '/landing/long.mp4',
  title: 'podcast-interview.mp4',
  duration: '1:09',
  quality: '1080p',
};

export const LANDING_CLIPS: LandingClip[] = [
  { img: '/landing/clip1.jpg', video: '/landing/clip1.mp4', score: 97, duration: '0:12', range: '0:02 – 0:14', emotion: 'High Energy', caption: 'AI writes code faster than any human alive.' },
  { img: '/landing/clip2.jpg', video: '/landing/clip2.mp4', score: 99, duration: '0:12', range: '0:02 – 0:14', emotion: 'Surprise', caption: 'On SWE-bench Verified, AI coding jumped from 60% to nearly 100% in one year.' },
  { img: '/landing/clip3.jpg', video: '/landing/clip3.mp4', score: 98, duration: '0:10', range: '0:00 – 0:10', emotion: 'Curiosity', caption: 'The first AI model that can reason like a scientist.' },
  { img: '/landing/clip4.jpg', video: '/landing/clip4.mp4', score: 96, duration: '0:10', range: '0:00 – 0:10', emotion: 'Excitement', caption: 'Robots learned to walk, run, and dance this year.' },
  { img: '/landing/clip5.jpg', video: '/landing/clip5.mp4', score: 98, duration: '0:13', range: '0:00 – 0:13', emotion: 'Inspiring', caption: 'The next decade belongs to those who build with AI.' },
];

export const FEATURE_PILLS = [
  'AI clipping',
  'AI captioning',
  'AI reframe',
  'AI B-Roll',
  'Speech enhance',
  'Virality score',
];
