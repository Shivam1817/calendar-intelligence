/** Static export: deployable to Vercel, GitHub Pages, or any static host.
 * In static mode the UI falls back to /sample.json (a snapshot taken from a
 * real live ingestion run) when the FastAPI backend is not reachable. */
const nextConfig = {
  output: "export",
  images: { unoptimized: true },
};
export default nextConfig;
