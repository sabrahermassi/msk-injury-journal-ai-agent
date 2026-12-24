import leaf from "./art/leaf.png";
import sprig from "./art/sprig.png";

// Every page: its heading, its own content, and a column of small cards on the right. `welcome` adds the art and the card.
export default function PageLayout({
  welcome,
  title,
  intro,
  rail,
  children,
}: {
  welcome?: boolean;
  title: React.ReactNode;
  intro: React.ReactNode;
  rail?: React.ReactNode; // the page's own cards, below the encouragement
  children: React.ReactNode;
}) {
  return (
    <main>
      <header className="page-head">
        <h1>{title}</h1>
        <p>{intro}</p>
        {welcome && <img className="sprig" src={sprig} alt="" />}
      </header>
      <div className="columns">
        <div className="column">{children}</div>
        <aside className="rail">
          {welcome && (
            <section className="card encouragement">
              <span aria-hidden="true">
                <img src={leaf} alt="" />
              </span>
              <div>
                <h2>Small steps, real progress.</h2>
                <p>Every note builds a clearer picture of your healing.</p>
              </div>
            </section>
          )}
          {rail}
        </aside>
      </div>
    </main>
  );
}
