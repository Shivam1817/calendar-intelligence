/** Static export: deployable to Vercel, GitHub Pages, or any static host.
 * In static mode the UI falls back to /sample.json (a snapshot taken from a
 * real live ingestion run) when the FastAPI backend is not reachable. */
const nextConfig = {
  output: "export",
  images: { unoptimized: true },
  // Set NEXT_PUBLIC_BASE_PATH=/<repo> only for the GitHub Pages build.
  basePath: process.env.NEXT_PUBLIC_BASE_PATH || "",
};
export default nextConfig;
