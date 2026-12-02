import { chromium } from "@playwright/test";
import { PDFDocument, StandardFonts } from "pdf-lib";
import { randomUUID } from "node:crypto";
import assert from "node:assert/strict";

const base = process.env.MEDIBOT_LIVE_URL || "http://127.0.0.1:8080";
const browser = await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE});
try {
  const page = await browser.newPage();
  const auth = await page.request.post(base+"/api/auth/register",{data:{name:"Browser test",email:randomUUID()+"@example.invalid",password:randomUUID()}});
  assert.ok(auth.ok());
  const {token}=await auth.json();
  await page.addInitScript(value=>localStorage.setItem("medibot_auth_token",value),token);
  await page.goto(base+"/upload");
  const pdf=await PDFDocument.create();
  pdf.addPage().drawText("Synthetic lecture notes for browser validation.",{x:30,y:450,size:16,font:await pdf.embedFont(StandardFonts.Helvetica)});
  let transfers=0;
  page.on("request",r=>{if(r.url().endsWith("/api/upload/batch"))transfers++;});
  await page.locator("input[type=file]").setInputFiles({name:"Browser lecture.pdf",mimeType:"application/pdf",buffer:Buffer.from(await pdf.save())});
  await page.getByText("Sufficient storage",{exact:true}).waitFor();
  assert.equal(transfers,0);
  await page.getByRole("button",{name:"Confirm upload"}).click();
  await page.getByRole("button",{name:"Delete index",exact:true}).waitFor({timeout:180000});
  assert.equal(transfers,1);
  page.once("dialog",d=>d.accept());
  await page.getByRole("button",{name:"Delete index",exact:true}).click();
  await page.getByRole("button",{name:"Re-index PDF"}).waitFor();
  const docs=await (await page.request.get(base+"/api/documents",{headers:{Authorization:"Bearer "+token}})).json();
  assert.equal(docs.documents[0].index_size_bytes,0);
  assert.equal(docs.documents[0].index_status,"removed");
  assert.ok(docs.documents[0].pdf_size_bytes>0);
  page.once("dialog",d=>d.accept());
  await page.getByRole("button",{name:"Delete PDF and all data"}).click();
  await page.getByText("Your library is ready for its first PDF.").waitFor();
  console.log("Verified real browser preflight, confirmed transfer, background indexing and both deletion actions.");
} finally {
  await browser.close();
}
