const RESULTS = "https://github.com/ParthAgrawal-07/incidentpilot/blob/main/docs/langgraph-comparison.md";

export function Accuracy() {
  return (
    <div>
      <table className="scores">
        <thead>
          <tr>
            <th scope="col">Question</th>
            <th scope="col">First answer</th>
            <th scope="col">In its top three</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <th scope="row">Which service is at fault?</th>
            <td>7 of 10</td>
            <td>10 of 10</td>
          </tr>
          <tr>
            <th scope="row">What exactly is the cause?</th>
            <td>3 of 10</td>
            <td>6 of 10</td>
          </tr>
        </tbody>
      </table>
      <p className="note">
        Early results from 10 of our 79 test failures, each run once on an earlier version. Half of them
        finished within 85 seconds. <a href={RESULTS}>Read how we measured</a>
      </p>
    </div>
  );
}
