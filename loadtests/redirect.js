import http from "k6/http";
import { check } from "k6";

// k6 reads this object as the test configuration.
export const options = {
  scenarios: {
    redirects: {
      executor: "ramping-vus",
      startVUs: 0,
      stages: [
        { duration: "10s", target: 10 }, // warm up to 10 fake users
        { duration: "20s", target: 10 }, // hold
        { duration: "5s", target: 0 },   // cool down
      ],
    },
  },
  thresholds: {
    http_req_failed: ["rate<0.01"],   // fail if >1% requests error
    http_req_duration: ["p(95)<500"], // fail if 95% are slower than 500ms
  },
};

// k6 runs this function over and over, once per virtual user.
export default function () {
  const url = `${__ENV.BASE_URL}/${__ENV.CODE}`;
  const res = http.get(url, { redirects: 0 });

  check(res, {
    "status is 302": (r) => r.status === 302,
  });
}
