"""Public request contracts. Identity and ownership never come from these payloads."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

class Payload(BaseModel):
    model_config=ConfigDict(extra='forbid')

class Email(Payload):
    email:str=Field(min_length=3,max_length=254)

class Login(Email):
    password:str=Field(min_length=1,max_length=128)

class Registration(Login):
    name:str=Field(min_length=1,max_length=100)

class Password(Payload):
    password:str=Field(min_length=1,max_length=128)

class Token(Payload):
    token:str=Field(min_length=43,max_length=43)

class TokenPassword(Token,Password):
    pass

class Profile(Payload):
    name:str=Field(min_length=1,max_length=100)

class GoogleStart(Payload):
    purpose:Literal['login','link','reauth']='login'

class Confirmation(Payload):
    confirmation:str=Field(max_length=254)
