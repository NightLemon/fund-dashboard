import * as https from "https";
import * as http from "http";

interface EstimationItem {
  code: string;
  estimated_nav: number;
  estimated_change_pct: number;
  base_nav: number;
}

export async function fetchEstimations(
  baseUrl: string
): Promise<EstimationItem[]> {
  const url = `${baseUrl}/api/v1/funds`;

  return new Promise((resolve, reject) => {
    const client = url.startsWith("https") ? https : http;
    const req = client.get(url, { timeout: 5000 }, (res) => {
      let data = "";
      res.on("data", (chunk: string) => (data += chunk));
      res.on("end", () => {
        try {
          const funds = JSON.parse(data) as EstimationItem[];
          resolve(funds);
        } catch (e) {
          reject(e);
        }
      });
    });
    req.on("error", reject);
    req.on("timeout", () => {
      req.destroy();
      reject(new Error("Request timeout"));
    });
  });
}
