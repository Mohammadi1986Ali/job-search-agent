import os
import csv
import io
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from fastapi import UploadFile, File
from fastapi.responses import Response
from sqlalchemy import Text, Integer, ForeignKey, delete
from app.crawler import crawl
from pathlib import Path
from fastapi.responses import FileResponse
from contextlib import asynccontextmanager
from uuid import uuid4
from fastapi import FastAPI, Depends, HTTPException
from pydantic import BaseModel, HttpUrl, ConfigDict, Field, field_validator
from sqlalchemy import create_engine, String, Boolean, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, Session
from sqlalchemy.exc import IntegrityError

class Base(DeclarativeBase):
    pass

class Company(Base):
    __tablename__ = "companies"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    name: Mapped[str] = mapped_column(String(250))
    name_key: Mapped[str] = mapped_column(String(500), unique=True)
    industry: Mapped[str | None] = mapped_column(String(250))
    website_url: Mapped[str | None] = mapped_column(String(2048))
    career_url: Mapped[str | None] = mapped_column(String(2048))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)

class Scan(Base):
    __tablename__ = "scans"
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String(40))
    details: Mapped[str] = mapped_column(Text, default="")
    pages: Mapped[int] = mapped_column(Integer, default=0)
    checked_at: Mapped[str] = mapped_column(String(60), default="")

class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id"))
    title: Mapped[str] = mapped_column(String(500))
    location: Mapped[str] = mapped_column(String(500))
    url: Mapped[str] = mapped_column(Text)
    classification: Mapped[str] = mapped_column(String(20))

class CompanyInput(BaseModel):
    name: str = Field(min_length=1, max_length=250)
    industry: str | None = Field(default=None, max_length=250)
    website_url: HttpUrl | None = None
    career_url: HttpUrl | None = None
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def clean_name(cls, value):
        value = " ".join(value.split())
        if not value:
            raise ValueError("Company name is required")
        return value

class CompanyOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    industry: str | None
    website_url: str | None
    career_url: str | None
    enabled: bool

def create_app(database_url=None):
    engine = create_engine(database_url or os.environ.get("DATABASE_URL", "sqlite:///./companies.db"), pool_pre_ping=True)

    executor = ThreadPoolExecutor(max_workers=4)
    lock = Lock()

    @asynccontextmanager
    async def lifespan(app):
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            for scan in session.scalars(select(Scan).where(Scan.status.in_(["queued","running"]))):
                scan.status = "interrupted"
            session.commit()
        yield
        executor.shutdown(wait=True)
        engine.dispose()

    api = FastAPI(title="Job Search Agent", lifespan=lifespan)

    def db():
        with Session(engine) as session:
            yield session

    def get_company(company_id, session):
        company = session.get(Company, company_id)
        if company is None or company.archived:
            raise HTTPException(404, "Company not found")
        return company

    def save(session, company, data):
        for key, value in data.model_dump(mode="json").items():
            setattr(company, key, value)
        company.name_key = data.name.casefold()
        session.add(company)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            raise HTTPException(409, "Company name already registered (including archived records)")
        session.refresh(company)
        return company

    @api.get("/", include_in_schema=False)
    def company_dashboard():
        return FileResponse(Path(__file__).parent / "static" / "index.html", media_type="text/html")

    @api.get("/health")
    def health():
        return {"status": "ok"}

    @api.get("/companies", response_model=list[CompanyOutput])
    def list_companies(session: Session = Depends(db)):
        return list(session.scalars(select(Company).where(Company.archived.is_(False)).order_by(Company.name)))

    @api.post("/companies", response_model=CompanyOutput, status_code=201)
    def add_company(data: CompanyInput, session: Session = Depends(db)):
        return save(session, Company(), data)

    @api.post("/import")
    async def import_companies(file: UploadFile = File(...), session: Session = Depends(db)):
        raw = await file.read(5_000_001)
        if len(raw)>5_000_000: raise HTTPException(413,"File too large")
        try:
            if (file.filename or "").lower().endswith(".xlsx"):
                from openpyxl import load_workbook
                rows = load_workbook(io.BytesIO(raw), read_only=True, data_only=True).active.values
                headers = [str(x or "").strip().lower() for x in next(rows)]
                records = (dict(zip(headers,row)) for row in rows)
            else:
                records = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
                records.fieldnames = [x.strip().lower() for x in (records.fieldnames or [])]
            added=skipped=0
            errors=[]
            for n,row in enumerate(records,2):
                try:
                    data=CompanyInput(name=str(row.get("name") or row.get("company") or ""), industry=row.get("industry") or None, website_url=row.get("website_url") or row.get("website") or None, career_url=row.get("career_url") or None, enabled=str(row.get("enabled","true")).lower() not in ("false","0","no"))
                    if session.scalar(select(Company).where(Company.name_key==data.name.casefold())):
                        skipped+=1
                        continue
                    save(session,Company(),data)
                    added+=1
                except Exception as e:
                    session.rollback()
                    errors.append({"row":n,"error":str(e)[:250]})
            return {"added":added,"skipped":skipped,"errors":errors}
        except Exception as e:
            raise HTTPException(400,str(e)[:300])

    @api.get("/export")
    def export_companies(session: Session = Depends(db)):
        out=io.StringIO()
        writer=csv.writer(out)
        writer.writerow(["name","industry","website_url","career_url","enabled"])
        for c in list_companies(session):
            writer.writerow([c.name,c.industry,c.website_url,c.career_url,c.enabled])
        return Response(out.getvalue(),media_type="text/csv",headers={"Content-Disposition":"attachment; filename=companies.csv"})

    def run_scan(company_id):
        with Session(engine) as session:
            scan=session.get(Scan,company_id)
            c=session.get(Company,company_id)
            if not c or not c.enabled or c.archived:
                scan.status="skipped"
                session.commit()
                return
            scan.status="running"
            session.commit()
            website,career=c.website_url,c.career_url
        try:
            jobs,status,errors,pages=crawl(website,career)
        except Exception as exc:
            jobs,status,errors,pages=[],"failed",[str(exc)],0
        with Session(engine) as session:
            scan=session.get(Scan,company_id)
            if status=="board_processed":
                session.execute(delete(Job).where(Job.company_id==company_id))
            for item in jobs:
                old=session.scalar(select(Job).where(Job.company_id==company_id,Job.url==item["url"]))
                if old:
                    for k,v in item.items(): setattr(old,k,v)
                else: session.add(Job(company_id=company_id,**item))
            scan.status=status
            scan.details="\n".join(errors)[:20000]
            scan.pages=pages
            scan.checked_at=datetime.now(timezone.utc).isoformat()
            session.commit()

    @api.post("/scan")
    def start_scan(company_id: str | None = None, session: Session = Depends(db)):
        with lock:
            q=select(Company).where(Company.enabled.is_(True),Company.archived.is_(False))
            if company_id: q=q.where(Company.id==company_id)
            ids=[]
            for c in session.scalars(q):
                scan=session.get(Scan,c.id)
                if scan and scan.status in ("queued","running"): continue
                if not scan: scan=Scan(company_id=c.id); session.add(scan)
                scan.status="queued"
                ids.append(c.id)
            session.commit()
            for cid in ids: executor.submit(run_scan,cid)
            return {"queued":len(ids)}

    @api.get("/scans")
    def scan_status(session: Session = Depends(db)):
        return [{"company_id":c.id,"company":c.name,"status":s.status if s else "not_searched","pages":s.pages if s else 0,"details":s.details if s else "","checked_at":s.checked_at if s else ""} for c,s in session.execute(select(Company,Scan).outerjoin(Scan,Scan.company_id==Company.id).where(Company.archived.is_(False)).order_by(Company.name))]

    @api.get("/jobs")
    def list_jobs(session: Session = Depends(db)):
        return [{"company":c.name,"title":j.title,"location":j.location,"url":j.url,"classification":j.classification} for j,c in session.execute(select(Job,Company).join(Company,Company.id==Job.company_id).where(Company.archived.is_(False)).order_by(Company.name,Job.title))]

    @api.get("/companies/{company_id}", response_model=CompanyOutput)
    def read_company(company_id: str, session: Session = Depends(db)):
        return get_company(company_id, session)

    @api.put("/companies/{company_id}", response_model=CompanyOutput)
    def update_company(company_id: str, data: CompanyInput, session: Session = Depends(db)):
        return save(session, get_company(company_id, session), data)

    @api.delete("/companies/{company_id}", status_code=204)
    def delete_company(company_id: str, session: Session = Depends(db)):
        company = get_company(company_id, session)
        company.archived = True
        company.enabled = False
        session.commit()

    return api

app = create_app()
