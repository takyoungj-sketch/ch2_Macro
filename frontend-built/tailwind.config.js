/** @type {import('tailwindcss').Config} */
export default {
  darkMode: "class",
  content: [
    "../shared/regression-ui/**/*.{ts,tsx}",
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
    "../shared/macro-shell/**/*.{js,ts,jsx,tsx}",
    "../shared/ai-assistant/**/*.{js,ts,jsx,tsx}",
    "../shared/ai2-entry/**/*.{js,ts,jsx,tsx}",
    "../shared/ai2-screen/**/*.{js,ts,jsx,tsx}",
    "../shared/stats-glossary/**/*.{js,ts,jsx,tsx}",
    "../shared/ui-window/**/*.{js,ts,jsx,tsx}",
    "../shared/analysis-help/**/*.{js,ts,jsx,tsx}",
  ],
  theme: { extend: {} },
  plugins: [],
};
