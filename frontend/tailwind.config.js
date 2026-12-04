import forms from "@tailwindcss/forms";

/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: "#13233b",
        muted: "#6d7f96",
        line: "#e5ebf2",
        canvas: "#f5f8fc",
        brand: {
          50: "#eff7ff",
          100: "#dceeff",
          500: "#2582dc",
          600: "#176fc4",
          700: "#15599c",
          900: "#11385f",
        },
      },
      fontFamily: {
        sans: ["Segoe UI", "Helvetica Neue", "sans-serif"],
        display: ["Segoe UI", "Helvetica Neue", "sans-serif"],
      },
      boxShadow: {
        card: "0 2px 8px rgba(31, 56, 88, 0.035), 0 12px 32px rgba(31, 56, 88, 0.035)",
      },
    },
  },
  plugins: [forms],
};
