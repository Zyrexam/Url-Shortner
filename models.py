from sqlalchemy.orm import declarative_base
from sqlalchemy import Column, String, Text
from pydantic import BaseModel, Field, field_validator

Base = declarative_base()

class Short(Base):
    __tablename__ = "shorts"

    code = Column(String(12), primary_key=True)
    url = Column(Text, index=True)

class URLRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2048)

    @field_validator("url")
    @classmethod
    def validate_url(cls, v: str) -> str:
        v = v.strip()
        if not v.startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")
        return v