// a static site: `next build` writes plain html to out/, no server needed
export default {
  output: "export",
  basePath: process.env.TRACER_BASE_PATH || "",
  images: { unoptimized: true },
};
