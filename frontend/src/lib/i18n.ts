export type Lang = 'en' | 'hi' | 'te';
export const LANGS: { code: Lang; label: string }[] = [
  { code: 'en', label: 'English' },
  { code: 'hi', label: 'हिन्दी' },
  { code: 'te', label: 'తెలుగు' },
];
const dict: Record<Lang, Record<string, string>> = {
  en: { nav_features: 'Features', nav_how: 'How it works', nav_pricing: 'Pricing', nav_faq: 'FAQ', nav_contact: 'Contact', nav_developers: 'Developers', login: 'Log in', start: 'Start Creating Free', hero_h1: 'Turn Long Videos Into Viral Shorts', hero_sub: 'Let AI find your best moments, create vertical clips, add captions, and prepare your content for social media in minutes.', hero_cta2: 'See How It Works' },
  hi: { nav_features: 'सुविधाएँ', nav_how: 'कैसे काम करता है', nav_pricing: 'कीमत', nav_faq: 'सवाल-जवाब', nav_contact: 'संपर्क', nav_developers: 'डेवलपर्स', login: 'लॉग इन करें', start: 'मुफ़्त में शुरू करें', hero_h1: 'लंबे वीडियो को वायरल शॉर्ट्स में बदलें', hero_sub: 'AI आपके बेहतरीन पल खोजे, वर्टिकल क्लिप बनाए, कैप्शन जोड़े और आपके कंटेंट को मिनटों में तैयार करे।', hero_cta2: 'देखें कैसे काम करता है' },
  te: { nav_features: 'ఫీచర్లు', nav_how: 'ఎలా పనిచేస్తుంది', nav_pricing: 'ధరలు', nav_faq: 'ప్రశ్నలు', nav_contact: 'సంప్రదించండి', nav_developers: 'డెవలపర్లు', login: 'లాగిన్', start: 'ఉచితంగా ప్రారంభించండి', hero_h1: 'పొడవైన వీడియోలను వైరల్ షార్ట్స్‌గా మార్చండి', hero_sub: 'AI మీ ఉత్తమ క్షణాలను కనుగొని, నిలువు క్లిప్‌లను సృష్టించి, క్యాప్షన్‌లు జోడించి, మీ కంటెంట్‌ను నిమిషాల్లో సిద్ధం చేస్తుంది.', hero_cta2: 'ఎలా పనిచేస్తుందో చూడండి' },
};
export function t(lang: Lang, key: string): string {
  return dict[lang]?.[key] ?? dict.en[key] ?? key;
}
export function getLang(): Lang {
  if (typeof window === 'undefined') return 'en';
  const v = window.localStorage.getItem('shortsage-lang');
  return v === 'hi' || v === 'te' ? v : 'en';
}
