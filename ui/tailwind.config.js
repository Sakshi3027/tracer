module.exports = {
  content: ["./app/**/*.tsx", "./components/**/*.tsx"],
  theme: {
    extend: {
      fontFamily: { mono: ["ui-monospace", "SFMono-Regular", "Menlo", "monospace"] },
      colors: { ink: "#0b0e14", panel: "#121722", line: "#1f2633", dim: "#8b95a7" },
    },
  },
};
